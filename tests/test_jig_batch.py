"""Tests of jig batch, the runner that starts each row of a batch file once it is ready.

jig batch runs jig start, jig wait, jig report and jig close from the directory it
lives in. Each test copies it into a tree of its own whose libexec directory holds
doubles of those four tools, so no session starts and no account is reached. The
doubles act on a fixture origin through a worker clone: the start double commits the
start line of impl/log/status.log, the wait double commits the unit's report as
"log: <ID>", the report double commits "report: <ID>", and the close double commits
the end line. What each double does next is set by files in the fake directory.
"""

import datetime
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock

from tests.support import (BUSY_DELAY, LIMIT, POLL, QUIET, ROOT, hold_clone_lock, load_tool,
                           run, wait_for)
from tests.units_support import NORMAL_SCREEN, UnitsTestCase

# The close delay that the tests of the close set, in whole seconds: short, so that the
# tests stay quick. A busy host can only make a close come later, never sooner, and the
# tests check only that it does not come sooner.
CLOSE_DELAY = BUSY_DELAY

# One script for the four doubles; the file name says which tool it stands for. Each
# call appends "<tool> <ID>" to calls. The exit code comes from codes/<tool>-<ID>, one
# code per call, 0 when the list is used up; a wait first sleeps the seconds that
# sleep/wait-<ID> gives for that call, and then, when until/wait-<ID> exists, waits
# until the file named on its first line holds the text of its second line, or until
# that file is gone when the name starts with "!", for at most the time limit of a test. A test that needs a unit to run on while something else
# happens waits for that event, so that a busy host cannot let the unit end first. A wait that lands the report also commits
# findings-<ID>, when it exists, as impl/log/<ID>-findings.md, the file that a pre-check
# or review session writes. A start writes the hold file when hold-at-start-<ID> exists,
# and the report of a unit does so after its commit when hold-after-<ID> exists: by then
# the unit's wait has ended, so the hold comes between the end of a unit and the next
# start, whatever the timing of the host. jig batch also
# imports jig close for its prompt reader; then the double is the real jig close.
DOUBLE = """#!/usr/bin/env python3
import datetime
import fcntl
import os
import pathlib
import signal
import subprocess
import sys
import time

if __name__ != "__main__":
    __file__ = "@REAL_CLOSE@"
    exec(compile(pathlib.Path(__file__).read_text(), __file__, "exec"))
else:
    fake = pathlib.Path(os.environ["FAKE"])
    clone = os.environ["DOUBLE_CLONE"]
    tool = pathlib.Path(sys.argv[0]).name.removeprefix("jig-")
    args = sys.argv[1:]
    unit = args[2] if tool == "start" else args[1]

    def record(line):
        with open(fake / "calls", "a") as stream:
            stream.write(line + "\\n")

    def take(name, default):
        path = fake / name
        words = path.read_text().split() if path.exists() else []
        if not words:
            return default
        path.write_text(" ".join(words[1:]))
        return words[0]

    def git(*words):
        subprocess.run(["git", "-C", clone, *words], check=True, capture_output=True)

    def commit(subject, append=None, write=None, findings=None):
        # Two waits of one batch can land their reports at the same time, and git
        # refuses a second commit in a clone while the first holds its index.
        with open(fake / "commit.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            commit_locked(subject, append, write, findings)

    def commit_locked(subject, append, write, findings):
        log = pathlib.Path(clone) / "impl" / "log"
        log.mkdir(parents=True, exist_ok=True)
        if append:
            head = subprocess.run(["git", "-C", clone, "rev-parse", "HEAD"], check=True,
                                  capture_output=True, text=True).stdout.strip()
            now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            with open(log / "status.log", "a") as stream:
                stream.write(f"{now} {unit} {append} {head}\\n")
        if write:
            (log / f"{unit}-report.md").write_text(write)
        if findings is not None:
            (log / f"{unit}-findings.md").write_text(findings)
        git("add", "-A")
        git("commit", "-q", "--no-verify", "--allow-empty", "-m", subject)
        git("push", "-q", "origin", "HEAD")

    if tool in ("start", "report", "close") and (fake / "clone-lock").exists():
        # The real commands take the lock of the orchestrator's clone; with this file
        # the double takes it too, so that a batch that held it while it ran them
        # would make the double refuse once its wait runs out.
        sys.path.insert(0, str(pathlib.Path(sys.argv[0]).parent.parent / "lib"))
        import jig_clone_lock
        clone_lock = jig_clone_lock.CloneLock(args[0], tool, unit, clone)
        try:
            clone_lock.take()
        except jig_clone_lock.Busy as error:
            print(f"jig {tool}: refused: clone: {error}", file=sys.stderr)
            sys.exit(1)
        record(f"locked {tool} {unit}")

    if tool == "start":
        # The second line of the account file of the prompt's account, which the batch
        # writes before the start.
        account = pathlib.Path(args[3]).read_text().split("(", 1)[1].split(",", 1)[0]
        progress = pathlib.Path(os.environ["JIG_BATCH_DIR"]) / f"{args[0]}-{account}"
        lines = progress.read_text().splitlines() if progress.exists() else []
        shown = lines[1] if len(lines) > 1 else "none"
        record(f"start {unit} role={args[1]} prompt={args[3]} {args[4]}={args[5]} "
               f"progress={shown}")
        hold = fake / f"hold-at-start-{unit}"
        if hold.exists():
            hold.unlink()
            (pathlib.Path(os.environ["JIG_HOLD_DIR"]) / args[0]).write_text("held")
    else:
        record(f"{tool} {unit}")
    if tool == "wait":
        def ended(number, frame):
            record(f"ended wait {unit}")
            sys.exit(143)
        signal.signal(signal.SIGTERM, ended)
        time.sleep(float(take(f"sleep/wait-{unit}", "0")))
        awaited = fake / "until" / f"wait-{unit}"
        if awaited.exists():
            path, text = awaited.read_text().split("\\n")[:2]
            deadline = time.monotonic() + @LIMIT@

            def come():
                # A path with a leading "!" waits for that file to be gone instead.
                if path.startswith("!"):
                    return not os.path.exists(path[1:])
                return os.path.exists(path) and text in pathlib.Path(path).read_text()

            while time.monotonic() < deadline and not come():
                time.sleep(@POLL@)
    code = int(take(f"codes/{tool}-{unit}", "0"))
    if tool == "start" and code == 0:
        commit(f"status: {unit} start", append="start started")
    elif tool == "wait" and code == 0:
        status = take(f"status-{unit}", "OK:_done").replace("_", " ")
        findings = fake / f"findings-{unit}"
        commit(f"log: {unit}", write=status + "\\n",
               findings=findings.read_text() if findings.exists() else None)
    elif tool == "wait":
        print(f"screen of {unit} after exit {code}")
    elif tool == "report" and code == 0:
        commit(f"report: {unit}")
        hold = fake / f"hold-after-{unit}"
        if hold.exists():
            hold.unlink()
            (pathlib.Path(os.environ["JIG_HOLD_DIR"]) / args[0]).write_text("held")
    elif tool == "close" and code == 0:
        report = pathlib.Path(clone) / "impl" / "log" / f"{unit}-report.md"
        word = report.read_text().split(":", 1)[0].strip()
        commit(f"status: {unit} end", append=f"end {word}")
    sys.exit(code)
"""

# Stands in for the installed jig on PATH, which jig batch must never call.
INSTALLED_JIG = """#!/bin/bash
echo "installed jig $*" >> "$FAKE/calls"
exit 99
"""

# Findings files as a pre-check or review session writes them: a heading per finding,
# then its fields. The info file also mentions a must-fix heading in the middle of a
# line, which must not count.
FINDING_FIELDS = "file: libexec/jig-x  line: 3  commit: abc1234\nrule: r\nproblem: p\noptions: o\n"
MUST_FIX = "### F-1 must-fix\n" + FINDING_FIELDS + "### F-2 info\n" + FINDING_FIELDS
SHOULD_FIX = "### F-1 should-fix\n" + FINDING_FIELDS + "### F-2 should-fix\n" + FINDING_FIELDS
INFO_ONLY = ("### F-1 info\n" + FINDING_FIELDS +
             "problem: the prompt says ### F-9 must-fix in the middle of a line\n")
NO_FINDING = "No findings: the prompt agrees with the tree and the spec.\n"
# Findings in forms that the count does not read: a table row with its class in a cell,
# and a heading of another form. Each stands on line 3, after a title and a blank line.
TABLE_ROW = ("# Review\n\n"
             "| F1 | must-fix (a missed file) | libexec/jig-x | the file is not read |\n")
OTHER_HEADING = "# Review\n\n## F1: must-fix\n" + FINDING_FIELDS
# Prose that names the classes, as the summary of a findings file does, counts for
# nothing and does not stop the batch.
INFO_AND_PROSE = "### F-1 info\n" + FINDING_FIELDS + "No must-fix or should-fix finding.\n"

TIMESTAMPED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}[+-][0-9:]{5} \S")


class BatchCase(UnitsTestCase):
    """A tree with jig batch and the doubles, prompts in the orchestrator's home, a hold
    directory, and a worker clone the doubles push from."""

    def setUp(self):
        super().setUp()
        self.tree = self.tmp / "tree"
        (self.tree / "libexec").mkdir(parents=True)
        (self.tree / "lib").symlink_to(ROOT / "lib")
        for name in ("jig-batch", "jig-hold", "jig-unhold"):
            shutil.copy(ROOT / "libexec" / name, self.tree / "libexec" / name)
        double = DOUBLE.replace("@REAL_CLOSE@", str(ROOT / "libexec" / "jig-close")) \
            .replace("@LIMIT@", str(LIMIT)).replace("@POLL@", str(POLL))
        for name in ("start", "wait", "report", "close"):
            path = self.tree / "libexec" / f"jig-{name}"
            path.write_text(double, encoding="utf-8")
            path.chmod(0o755)
        self.script("jig", INSTALLED_JIG)
        for name in ("codes", "sleep", "until"):
            (self.fake / name).mkdir()
        self.hold_dir = self.tmp / "hold"
        self.hold_dir.mkdir()
        self.prompts = self.home / "ws" / "prompts" / "jig"
        self.prompts.mkdir(parents=True)
        self.srv = self.tmp / "srv"

    def base_env(self, **extra):
        # jig batch reads the end point of a hold under JIG_SRV at each report OK, and
        # must never read the host's.
        # The setup of the base class calls this before self.srv is set.
        extra.setdefault("JIG_SRV", str(self.tmp / "srv"))
        return super().base_env(**extra)

    def prompt(self, unit, account="implementer", role="impl"):
        (self.prompts / f"{unit}.md").write_text(
            f"# {unit}  paste into: jig-{role}-{unit} ({account}, ~/ws/src/jig-dev)\n",
            encoding="utf-8")

    def row(self, unit, minutes="30", depends="-", kind=None, account="implementer",
            role="impl"):
        self.prompt(unit, account, role)
        fields = [unit, f"~/ws/prompts/jig/{unit}.md", minutes, depends]
        return "\t".join(fields + ([kind] if kind else []))

    def control(self, name, text):
        (self.fake / name).write_text(text, encoding="utf-8")

    def wait_until(self, unit, path, text):
        """Make the wait of the unit run on until the file holds the text."""
        self.control(f"until/wait-{unit}", f"{path}\n{text}\n")

    def wait_until_called(self, unit, call):
        """Make the wait of the unit run on until the batch has made the call."""
        self.wait_until(unit, self.fake / "calls", call)

    def wait_until_gone(self, unit, path):
        """Make the wait of the unit run on until the file is gone."""
        self.control(f"until/wait-{unit}", f"!{path}\n\n")

    def batch(self, *rows, delay="0", **extra):
        path = self.tmp / "batch.tsv"
        path.write_text("".join(row + "\n" for row in rows), encoding="utf-8")
        env = self.base_env(DOUBLE_CLONE=str(self.seed), JIG_HOLD_DIR=str(self.hold_dir),
                            JIG_BATCH_CLOSE_DELAY=delay, **extra)
        return run([self.tree / "libexec" / "jig-batch", "jig", path], env=env)

    def calls(self):
        path = self.fake / "calls"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [" ".join(line.split()[:2]) if line.startswith("start ") else line
                for line in lines]

    def start_lines(self):
        return [line for line in (self.fake / "calls").read_text().splitlines()
                if line.startswith("start ")]

    def assert_stopped(self, result, code, text):
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        stops = [line for line in result.stdout.splitlines() if " stop: " in line]
        self.assertEqual(len(stops), 1, result.stdout)
        self.assertIn(text, stops[0])

    def one_unit(self, unit):
        return [f"start {unit}", f"wait {unit}", f"report {unit}", f"close {unit}"]

    def earlier_unit(self, unit, report=True):
        """Put on origin a unit of an earlier batch that reported OK and was closed."""
        log = self.seed / "impl" / "log"
        log.mkdir(parents=True, exist_ok=True)
        (log / f"{unit}-report.md").write_text("OK: done\n")
        with open(log / "status.log", "a") as stream:
            stream.write(f"2026-11-01T10:00:00+00:00 {unit} start started abc\n")
        self.ok(["git", "-C", self.seed, "add", "-A"])
        self.push_subject(f"log: {unit}")
        if report:
            self.push_subject(f"report: {unit}")
        with open(log / "status.log", "a") as stream:
            stream.write(f"2026-11-01T11:00:00+00:00 {unit} end OK abc\n")
        self.ok(["git", "-C", self.seed, "add", "-A"])
        self.push_subject(f"status: {unit} end")


class BatchRunTest(BatchCase):

    def test_three_ok_units_run_in_file_order_each_reported_and_closed(self):
        # Three units in one account report OK: each is started, waited for, reported
        # and closed before the next starts, and the batch exits 0.
        result = self.batch(self.row("u1"), self.row("u2", minutes="45"), self.row("u3"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(),
                         self.one_unit("u1") + self.one_unit("u2") + self.one_unit("u3"))
        second = self.start_lines()[1]
        self.assertIn("role=impl", second)
        self.assertIn(f"prompt={self.prompts / 'u2.md'}", second)
        self.assertIn("--expected=45", second)
        lines = result.stdout.splitlines()
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, TIMESTAMPED)
        self.assertIn("report u2: OK", result.stdout)

    def test_the_batch_runs_the_tools_beside_it_and_never_the_installed_jig(self):
        # The installed jig on PATH would record its call and fail; the doubles in
        # the batch's own directory are the ones that run.
        result = self.batch(self.row("u1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u1"))

    def test_the_account_file_names_each_start_and_is_removed_at_exit(self):
        # Each start sees "<k>/<n> <ID>" as the second line of the account file of its
        # account; after the batch the file is gone, and the file of the project alone,
        # which older batches wrote, was never made.
        result = self.batch(self.row("u1"), self.row("u2"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        starts = self.start_lines()
        self.assertTrue(starts[0].endswith("progress=1/2 u1"), starts[0])
        self.assertTrue(starts[1].endswith("progress=2/2 u2"), starts[1])
        self.assertEqual(list(self.batch_dir.iterdir()), [])

    def test_the_progress_directory_is_made_when_it_is_missing(self):
        # A batch directory that does not exist yet is made before the first start.
        missing = self.tmp / "run" / "batch"
        result = self.batch(self.row("u1"), JIG_BATCH_DIR=str(missing))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(missing.is_dir())
        self.assertFalse((missing / "jig").exists())


class BatchCloneLockTest(BatchCase):
    """The lock of the orchestrator's clone, which the batch takes only for its looks."""

    def test_a_look_at_origin_stops_the_batch_with_14_when_the_lock_stays_held(self):
        # A fixture process holds the lock as a jig report for longer than the wait of
        # 2 seconds: the first look at origin stops the batch with 14 and a line that
        # names the holder, and no row starts.
        holder = hold_clone_lock(self, self.base_env())
        result = self.batch(self.row("u1"), JIG_CLONE_LOCK_WAIT="2")
        self.assert_stopped(result, 14, f"is held by jig report u12 (pid {holder.pid}); "
                                        f"waited 2 s")
        self.assertEqual(self.calls(), [])

    def test_the_batch_holds_no_lock_while_its_commands_run(self):
        # Each double of jig start, jig report and jig close takes the lock, with a wait
        # of 2 seconds: had the batch kept the lock of its look while it ran them, each
        # would refuse. Two units run, and each command got the lock.
        self.control("clone-lock", "")
        result = self.batch(self.row("u1"), self.row("u2"), JIG_CLONE_LOCK_WAIT="2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        locked = [line for line in self.calls() if line.startswith("locked ")]
        self.assertEqual(locked, [f"locked {tool} {unit}" for unit in ("u1", "u2")
                                  for tool in ("start", "report", "close")])
        self.assertNotIn("waits for", result.stdout + result.stderr)


class BatchStopTest(BatchCase):

    def test_a_needs_eric_report_stops_the_batch_and_closes_the_worker(self):
        # The first unit reports NEEDS ERIC: the second never starts, and the worker
        # that reported is still closed before the batch exits.
        self.control("status-u1", "NEEDS_ERIC:_a_choice")
        result = self.batch(self.row("u1"), self.row("u2"))
        self.assert_stopped(result, 3, "u1: NEEDS ERIC")
        self.assertEqual(self.calls(), self.one_unit("u1"))

    def test_a_failed_report_stops_the_batch_and_a_rerun_starts_that_unit_again(self):
        # jig report fails for the second unit: the batch stops before the third, and
        # leaves the second unclosed. A rerun of the same file skips the first and
        # starts the second again.
        self.control("codes/report-u2", "1")
        rows = (self.row("u1"), self.row("u2"), self.row("u3"))
        result = self.batch(*rows)
        self.assert_stopped(result, 4, "u2: jig report failed")
        self.assertEqual(self.calls(), self.one_unit("u1") + ["start u2", "wait u2",
                                                              "report u2"])
        (self.fake / "calls").unlink()
        again = self.batch(*rows)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("skipped u1: closed OK already", again.stdout)
        self.assertEqual(self.calls(), self.one_unit("u2") + self.one_unit("u3"))

    def test_a_hold_stops_before_the_next_unit_and_a_rerun_after_unhold_starts_it(self):
        # The hold is set while the first unit runs: it still reports and is closed,
        # and the second does not start. After jig unhold, a rerun skips the first
        # and starts the second.
        self.control("hold-after-u1", "")
        rows = (self.row("u1"), self.row("u2"))
        result = self.batch(*rows)
        self.assert_stopped(result, 5, "jig is held")
        self.assertEqual(self.calls(), self.one_unit("u1"))
        self.assertFalse((self.batch_dir / "jig").exists())
        unhold = run([ROOT / "libexec" / "jig-unhold", "jig"],
                     env=self.base_env(JIG_HOLD_DIR=str(self.hold_dir)))
        self.assertEqual(unhold.returncode, 0, unhold.stderr)
        (self.fake / "calls").unlink()
        again = self.batch(*rows)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("skipped u1: closed OK already", again.stdout)
        self.assertEqual(self.calls(), self.one_unit("u2"))

    def check_wait_stop(self, wait_code, batch_code, text):
        # jig wait ends with the given code on the first unit: the batch stops with
        # its own code before the second unit, and nothing is reported or closed.
        self.control("codes/wait-u1", str(wait_code))
        result = self.batch(self.row("u1"), self.row("u2"))
        self.assert_stopped(result, batch_code, f"u1: {text}")
        self.assertEqual(self.calls(), ["start u1", "wait u1"])
        return result

    def test_a_dialog_stops_the_batch_and_shows_the_screen(self):
        result = self.check_wait_stop(3, 6, "a dialog in the session")
        self.assertIn("screen of u1 after exit 3", result.stdout)

    def test_a_timeout_stops_the_batch(self):
        self.check_wait_stop(4, 7, "the timeout of 3x the expected time")

    def test_a_session_that_ended_without_a_report_stops_the_batch(self):
        self.check_wait_stop(6, 8, "the session ended without a report")

    def test_an_unreachable_account_stops_the_batch(self):
        self.check_wait_stop(7, 9, "the worker account could not be reached")

    def test_a_unit_that_stopped_with_a_commit_not_pushed_stops_the_batch(self):
        # The state file told jig wait that the unit is idle with nothing left running,
        # so the batch does not wait again, and shows what jig wait printed.
        result = self.check_wait_stop(8, 8, "the unit stopped without a report, with a "
                                            "commit that is not pushed")
        self.assertIn("screen of u1 after exit 8", result.stdout)

    def test_a_unit_that_stopped_with_no_report_stops_the_batch(self):
        result = self.check_wait_stop(9, 8, "the unit stopped without a report")
        self.assertIn("screen of u1 after exit 9", result.stdout)

    def test_a_fault_of_the_state_file_stops_the_batch_with_its_own_code(self):
        result = self.check_wait_stop(10, 17, "a fault of the state file")
        self.assertIn("screen of u1 after exit 10", result.stdout)

    def test_help_names_the_stops_on_the_state_of_a_unit(self):
        result = run([self.tree / "libexec" / "jig-batch", "--help"], env=self.base_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("  8  the unit ended or stopped without a report (jig wait 6, 8 or 9)",
                      result.stdout)
        self.assertIn(" 17  a fault of the state file (jig wait 10)", result.stdout)

    def test_a_refusal_by_jig_wait_stops_the_batch(self):
        self.check_wait_stop(1, 10, "jig wait refused, exit 1")

    def test_a_refused_start_stops_the_batch(self):
        # jig start refuses the first unit, as it does for a unit with a live lock.
        self.control("codes/start-u1", "1")
        result = self.batch(self.row("u1"), self.row("u2"))
        self.assert_stopped(result, 11, "jig start refused u1")
        self.assertEqual(self.calls(), ["start u1"])

    def test_a_refused_close_stops_the_batch_before_the_next_start(self):
        # The close of the first worker, due before the second start in the same
        # account, is refused: the second unit does not start.
        self.control("codes/close-u1", "1")
        result = self.batch(self.row("u1"), self.row("u2"))
        self.assert_stopped(result, 12, "jig close refused u1")
        self.assertEqual(self.calls(), self.one_unit("u1"))


def load_batch():
    """Load jig batch as a module, for the tests of its plain functions."""
    return load_tool(ROOT / "libexec" / "jig-batch")


def said_at(output, text):
    """Return the time of the first line of jig batch's output that holds the text."""
    line = next(line for line in output.splitlines() if text in line)
    return datetime.datetime.fromisoformat(line.split(" ", 1)[0])


class BatchCloseTest(BatchCase):

    def test_a_stopped_batch_closes_its_reporting_worker_after_the_delay_then_exits(self):
        # The only unit reports NEEDS ERIC, which stops the batch at once. Its worker is
        # still closed, but only once the close delay has passed since the report, and
        # the close is the last thing the batch does. The output gives whole seconds,
        # so two lines that many seconds apart differ by at least that many.
        self.control("status-u1", "NEEDS_ERIC:_a_choice")
        result = self.batch(self.row("u1"), delay=str(CLOSE_DELAY))
        self.assert_stopped(result, 3, "u1: NEEDS ERIC")
        self.assertEqual(self.calls(), self.one_unit("u1"))
        reported = said_at(result.stdout, "report u1: ")
        closed = said_at(result.stdout, "closed u1 in implementer")
        self.assertGreaterEqual((closed - reported).total_seconds(), CLOSE_DELAY,
                                result.stdout)
        lines = result.stdout.splitlines()
        stop = next(index for index, line in enumerate(lines) if " stop: " in line)
        self.assertLess(stop, lines.index(next(line for line in lines
                                               if "closed u1 in implementer" in line)))

    def test_the_delay_is_60_seconds_by_default_and_a_whole_number(self):
        # With no value, the delay is 60 seconds. A value that is not a whole number
        # of seconds refuses the batch before any start.
        batch = load_batch()
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(batch.close_delay(), 60)
        with mock.patch.dict(os.environ, {"JIG_BATCH_CLOSE_DELAY": "90"}, clear=True):
            self.assertEqual(batch.close_delay(), 90)
        for value in ("1.5", "-1", "1m"):
            result = self.batch(self.row("u1"), delay=value)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(f"JIG_BATCH_CLOSE_DELAY must be a whole number of seconds, not "
                          f"{value}", result.stdout + result.stderr)
            self.assertEqual(self.calls(), [])

    def test_the_worker_is_closed_before_the_next_start_in_its_account(self):
        # With a close delay longer than the units take, the first worker is closed
        # right before the second start in the same account; the last one is closed
        # when its delay has passed, before the batch exits.
        began = time.monotonic()
        result = self.batch(self.row("u1"), self.row("u2"), delay=str(CLOSE_DELAY))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u1") + self.one_unit("u2"))
        self.assertGreaterEqual(time.monotonic() - began, CLOSE_DELAY)

    def test_a_close_in_another_account_ends_jig_wait_and_starts_it_again(self):
        # The first unit runs as specwriter, the second as implementer, and the second
        # depends on the first, so it starts after the first report. The first's
        # close falls due during the second's wait: that wait is ended, the close
        # runs, and a new wait sees the report. The first wait would sleep for the time
        # limit of a test, so a batch that ends within that limit cannot have waited it
        # out. The close comes no sooner than the close delay after the first report,
        # although no start follows in the first unit's account; the output gives whole
        # seconds, so two lines that many seconds apart differ by at least that many.
        self.control("sleep/wait-u2", f"{LIMIT} 0")
        began = time.monotonic()
        result = self.batch(self.row("u1", account="specwriter", role="spec"),
                            self.row("u2", depends="u1"), delay=str(CLOSE_DELAY))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), ["start u1", "wait u1", "report u1",
                                        "start u2", "wait u2", "ended wait u2", "close u1",
                                        "wait u2", "report u2", "close u2"])
        self.assertLess(time.monotonic() - began, LIMIT)
        reported = said_at(result.stdout, "report u1: ")
        closed = said_at(result.stdout, "closed u1 in specwriter")
        self.assertGreaterEqual((closed - reported).total_seconds(), CLOSE_DELAY,
                                result.stdout)
        self.assertIn("ended jig wait on u2 for a close that fell due", result.stdout)
        start_u2 = self.start_lines()[1]
        self.assertIn("role=impl", start_u2)


class BatchEventsCase(BatchCase):
    """A batch test that reads the orchestrator's event file, which jig batch appends to.

    self.orch is the orchestrator's folder under the reviews, self.events the event
    file in it, and self.path the place of the batch file of the test.
    """

    def setUp(self):
        super().setUp()
        self.orch = self.home / "ws" / "reviews" / "jig" / "orch"
        self.orch.mkdir(parents=True)
        self.events = self.orch / "events.log"
        self.path = self.tmp / "batch.tsv"

    def event_lines(self):
        """Return the lines of the event file, none while jig batch has written none."""
        return self.events.read_text(encoding="utf-8").splitlines() \
            if self.events.exists() else []

    def spec_row(self, unit, depends="-"):
        return self.row(unit, depends=depends, account="specwriter", role="spec")

    def start_batch(self, name, *rows, delay="0", **extra):
        """Start jig batch on a file of the rows in the background; return the process,
        the path of its batch file and the file of its output."""
        path = self.tmp / name
        path.write_text("".join(row + "\n" for row in rows), encoding="utf-8")
        output = self.tmp / f"{name}.out"
        env = self.base_env(DOUBLE_CLONE=str(self.seed), JIG_HOLD_DIR=str(self.hold_dir),
                            JIG_BATCH_CLOSE_DELAY=delay, **extra)
        with open(output, "w", encoding="utf-8") as stream:
            process = subprocess.Popen([self.tree / "libexec" / "jig-batch", "jig", path],
                                       env=env, stdout=stream, stderr=subprocess.STDOUT)

        def end():
            if process.poll() is None:
                process.kill()
            process.wait()

        self.addCleanup(end)
        return process, path, output

    def until(self, test, what):
        if not wait_for(test):
            self.fail(f"{what} did not come within {LIMIT} s")

    def another_batch(self):
        """Return the pid of a process that looks like a running jig batch."""
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                                    "jig-batch"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process.pid


class BatchAtOnceTest(BatchEventsCase):
    """Rows of different accounts run at the same time; one account runs one row."""

    def tools_called(self):
        """Return the calls of the tools, each once, without the ends of a wait that the
        batch ended for a report, a start or a close in another account."""
        return {call for call in self.calls() if not call.startswith("ended ")}

    def first_report(self):
        return next(index for index, call in enumerate(self.calls())
                    if call.startswith("report "))

    def test_a_spec_row_and_an_implementer_row_with_no_dependency_start_at_once(self):
        # The spec row's wait runs on until the implementer row has started, so a batch
        # that ran one row at a time would report the spec row before it starts the
        # implementer row.
        self.wait_until_called("s1", "start u1")
        result = self.batch(self.spec_row("s1"), self.row("u1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls()
        self.assertEqual(calls[:2], ["start s1", "start u1"])
        self.assertLess(calls.index("start u1"), self.first_report(), calls)
        self.assertEqual(self.tools_called(), set(self.one_unit("s1") + self.one_unit("u1")))

    def test_an_implementer_row_that_depends_on_a_spec_row_starts_after_its_report(self):
        # u1 names s1; u2 names nothing and starts with s1, while s1 runs on.
        self.wait_until_called("s1", "start u2")
        result = self.batch(self.spec_row("s1"), self.row("u1", depends="s1"), self.row("u2"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls()
        self.assertEqual(calls[:2], ["start s1", "start u2"])
        self.assertLess(calls.index("report s1"), calls.index("start u1"), calls)

    def test_two_ready_implementer_rows_never_run_at_once_and_the_first_starts_first(self):
        # u1 and u2 are both ready from the start, in one account: u2 starts only after
        # u1 reported and its worker was closed, while the spec row ran beside u1.
        self.wait_until_called("s1", "start u2")
        result = self.batch(self.spec_row("s1"), self.row("u1"), self.row("u2"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls()
        self.assertEqual(calls[:2], ["start s1", "start u1"])
        self.assertLess(calls.index("close u1"), calls.index("start u2"), calls)

    def test_a_row_that_depends_on_a_later_row_waits_for_it(self):
        # u1 comes first in the file but names u2, so u2 runs first and u1 after it.
        result = self.batch(self.row("u1", depends="u2"), self.row("u2"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u2") + self.one_unit("u1"))

    def test_rows_that_depend_on_each_other_never_start_and_the_batch_ends_13(self):
        # Neither row can become ready; the batch does not wait for ever.
        result = self.batch(self.row("u1", depends="u2"), self.row("u2", depends="u1"))
        self.assertEqual(result.returncode, 13, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertIn("blocked u1: its depends-on IDs wait on each other", result.stdout)

    def test_a_hold_while_two_rows_run_starts_no_row_and_waits_for_both_reports(self):
        # The hold comes at the start of u1, while s1 runs too; u2 waits for the
        # account of u1. No row starts after the hold, both running rows report and
        # are closed, one line stopping: names both, and the batch exits 5. Both waits
        # run on until that line is written, so neither row can report before it.
        for unit in ("s1", "u1"):
            self.wait_until(unit, self.orch / "events.log", "stopping:")
        self.control("hold-at-start-u1", "")
        result = self.batch(self.spec_row("s1"), self.row("u1"), self.row("u2"))
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertEqual(self.tools_called(), set(self.one_unit("s1") + self.one_unit("u1")))
        stop =(f"stop: jig is held ({self.hold_dir / 'jig'}); u2 did not start")
        self.assertEqual(self.event_lines(), [
            f"batch: {self.path} stopping: {stop}; waits for s1 u1",
            f"batch: {self.path} ended: 5"])
        self.assertIn("report s1: OK", result.stdout)
        self.assertIn("report u1: OK", result.stdout)

    def test_a_needs_eric_report_lets_the_other_running_row_report_and_stops_with_3(self):
        # s1 reports NEEDS ERIC while u1 still runs: u1 goes on to its report and is
        # closed, u2 never starts, and the exit code is that of the first stop. u1's wait
        # runs on until the batch says that it stops, so u1 cannot report first.
        self.control("status-s1", "NEEDS_ERIC:_a_choice")
        self.wait_until("u1", self.orch / "events.log", "stopping:")
        result = self.batch(self.spec_row("s1"), self.row("u1"), self.row("u2"))
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(self.tools_called(), set(self.one_unit("s1") + self.one_unit("u1")))
        self.assertIn(f"batch: {self.path} stopping: stop: s1: NEEDS ERIC; waits for u1",
                      self.event_lines())

    def test_a_second_batch_in_a_used_account_is_refused_and_starts_no_row(self):
        # A running batch holds the implementer account. The second batch would use the
        # spec and implementer accounts: it names the account, starts nothing, and
        # removes the file of the spec account that it made before it found the other.
        pid = self.another_batch()
        used = self.batch_dir / "jig-implementer"
        used.write_text(f"{pid} first.tsv\n", encoding="utf-8")
        result = self.batch(self.spec_row("s1"), self.row("u1"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        reason = f"the account implementer is used by the running batch first.tsv (pid {pid})"
        self.assertIn(reason, result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.event_lines(), [f"batch: {self.path} refused: {reason}"])
        self.assertEqual(sorted(self.batch_dir.iterdir()), [used])
        self.assertEqual(used.read_text(encoding="utf-8"), f"{pid} first.tsv\n")

    def test_a_second_batch_in_other_accounts_runs(self):
        # The running batch holds the implementer account; a batch of the spec account
        # runs, and leaves the other batch's file as it was.
        pid = self.another_batch()
        used = self.batch_dir / "jig-implementer"
        used.write_text(f"{pid} first.tsv\n", encoding="utf-8")
        result = self.batch(self.spec_row("s1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("s1"))
        self.assertEqual(sorted(self.batch_dir.iterdir()), [used])

    def test_an_account_file_of_a_batch_that_no_longer_runs_is_replaced(self):
        # The file names this test's own process, which is not a jig batch, as a batch
        # killed by SIGKILL would leave it: the batch replaces it, says so, and runs.
        left = self.batch_dir / "jig-implementer"
        left.write_text(f"{os.getpid()} killed.tsv\n", encoding="utf-8")
        result = self.batch(self.row("u1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"replaced {left}, left by a jig batch that no longer runs",
                      result.stdout)
        self.assertEqual(self.calls(), self.one_unit("u1"))
        self.assertFalse(left.exists())


class BatchFreeAccountTest(BatchEventsCase):
    """An account whose rows are all done is given up while rows of another run on.

    The rows a1 and a2 run in the implementer account, b1 in the spec account."""

    def setUp(self):
        super().setUp()
        self.ours = self.batch_dir / "jig-implementer"
        self.spec_file = self.batch_dir / "jig-specwriter"

    def freed_at_close(self, unit, reports):
        """Wait until the batch has run jig report on the unit that many times, check
        that the file of the implementer account is still there in the delay before
        the close of its worker, then wait for the file to go and check that the close
        came first."""
        self.until(lambda: self.calls().count(f"report {unit}") >= reports,
                   f"report {reports} of {unit}")
        self.assertTrue(self.ours.exists())
        self.until(lambda: not self.ours.exists(), "the removal of the account file")
        self.assertEqual(self.calls().count(f"close {unit}"), reports)

    def test_an_account_is_freed_at_the_close_of_its_last_worker_and_a_second_batch_runs(self):
        # With a close delay of 2 s, the file of the implementer account stays from the
        # report of a2 to the close of its worker, and goes then, while b1 still runs,
        # with no line in the event file; the file of the spec account keeps its second
        # line, and jig status names only the spec account. A second batch with the
        # row c1 in the implementer account is then accepted and starts c1, which runs
        # on until the test lets it end. b1 runs on until c1 has started; at the exit
        # of the first batch, the file of the second batch is still there, and the
        # line ended: is the only line of the first batch.
        go = self.tmp / "go"
        self.wait_until_called("b1", "start c1")
        self.wait_until("c1", go, "go")
        first, path, _ = self.start_batch("first.tsv", self.row("a1"), self.row("a2"),
                                          self.spec_row("b1"), delay="2")
        self.freed_at_close("a2", 1)
        self.assertEqual(self.event_lines(), [])
        self.assertEqual(self.spec_file.read_text(encoding="utf-8").splitlines()[1:],
                         ["3/3 b1"])
        status = self.tool("status", "jig")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(status.stdout.splitlines()[1].split("\t")[4], "specwriter 3/3 b1")
        second, second_path, _ = self.start_batch("second.tsv", self.row("c1"))
        self.assertEqual(first.wait(timeout=LIMIT), 0)
        self.assertEqual(self.ours.read_text(encoding="utf-8").splitlines(),
                         [f"{second.pid} {second_path}", "1/1 c1"])
        self.assertEqual(self.event_lines(), [f"batch: {path} ended: 0"])
        go.write_text("go\n", encoding="utf-8")
        self.assertEqual(second.wait(timeout=LIMIT), 0)
        self.assertEqual(list(self.batch_dir.iterdir()), [])

    def test_a_row_that_reports_stopped_and_starts_again_keeps_its_account(self):
        # a1 is the only row of its account. Its second start still finds the account
        # file with its own line, and the account is freed only after the report OK,
        # while b1 runs on until the file is gone. No line tells of the removal.
        self.control("status-a1", "STOPPED:_context_limit OK:_done")
        self.wait_until_gone("b1", self.ours)
        result = self.batch(self.row("a1"), self.spec_row("b1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        starts = [line for line in self.start_lines() if line.startswith("start a1 ")]
        self.assertEqual(len(starts), 2)
        for line in starts:
            self.assertTrue(line.endswith("progress=1/2 a1"), line)
        path = self.tmp / "batch.tsv"
        self.assertEqual(self.event_lines(), [
            f"batch: {path} restart: a1 reported STOPPED; start 2 of 3",
            f"batch: {path} ended: 0"])

    def test_a_row_that_reports_stopped_for_the_last_time_frees_its_account(self):
        # a1 stops at each of its 3 starts, and each start still finds the account
        # file with its own line. A STOPPED worker is closed at once, so after the
        # close of the third one no row of the account is left, and the account is
        # freed while b1 runs on until the file is gone.
        self.control("status-a1", "STOPPED:_a STOPPED:_b STOPPED:_c")
        self.wait_until_gone("b1", self.ours)
        first, path, output = self.start_batch("batch.tsv", self.row("a1"),
                                               self.spec_row("b1"))
        # The file is made before the first start, so the wait for its removal
        # begins only after that start.
        self.until(lambda: "start a1" in self.calls(), "the first start of a1")
        self.until(lambda: not self.ours.exists(), "the removal of the account file")
        self.assertEqual(self.calls().count("close a1"), 3)
        self.assertEqual(first.wait(timeout=LIMIT), 13, output.read_text(encoding="utf-8"))
        starts = [line for line in self.start_lines() if line.startswith("start a1 ")]
        self.assertEqual(len(starts), 3)
        for line in starts:
            self.assertTrue(line.endswith("progress=1/2 a1"), line)
        self.assertEqual(self.event_lines(), [
            f"batch: {path} restart: a1 reported STOPPED; start 2 of 3",
            f"batch: {path} restart: a1 reported STOPPED; start 3 of 3",
            f"batch: {path} not OK: a1 reported STOPPED 3 times; its dependents are "
            f"blocked",
            f"batch: {path} ended: 13"])

    def test_a_row_blocked_by_needs_spec_frees_its_account_after_the_last_close(self):
        # a1 reports NEEDS SPEC and a2, which depends on it, will never start. The
        # account stays held until the worker of a1 is closed, 2 s after its report.
        self.control("status-a1", "NEEDS_SPEC:_IQ-1")
        self.wait_until_gone("b1", self.ours)
        first, path, output = self.start_batch("batch.tsv", self.row("a1"),
                                               self.row("a2", depends="a1"),
                                               self.spec_row("b1"), delay="2")
        self.freed_at_close("a1", 1)
        self.assertEqual(first.wait(timeout=LIMIT), 13, output.read_text(encoding="utf-8"))
        self.assertIn("blocked a2: a1 reported NEEDS SPEC", output.read_text(encoding="utf-8"))
        self.assertEqual(self.event_lines(), [f"batch: {path} ended: 13"])

    def test_a_row_that_waits_on_a_running_row_of_another_account_keeps_its_account(self):
        # a2 depends on b1. After the report of a1 and the close of its worker, a2 can
        # still start, so the file of the implementer account stays and a second batch
        # with a row in that account is refused. b1 runs on until that refusal; a2
        # starts after its report OK.
        self.wait_until("b1", self.events, "refused:")
        first, path, output = self.start_batch("first.tsv", self.row("a1"),
                                               self.row("a2", depends="b1"),
                                               self.spec_row("b1"), delay="2")
        self.until(lambda: "closed a1 in implementer" in output.read_text(encoding="utf-8"),
                   "the close of a1")
        time.sleep(QUIET)
        self.assertEqual(self.ours.read_text(encoding="utf-8").splitlines(),
                         [f"{first.pid} {path}"])
        second, second_path, second_output = self.start_batch("second.tsv", self.row("c1"))
        self.assertEqual(second.wait(timeout=LIMIT), 1)
        self.assertIn("the account implementer is used by the running batch",
                      second_output.read_text(encoding="utf-8"))
        self.assertEqual(first.wait(timeout=LIMIT), 0, output.read_text(encoding="utf-8"))
        calls = self.calls()
        self.assertNotIn("start c1", calls)
        self.assertLess(calls.index("report b1"), calls.index("start a2"), calls)


class BatchOtherBatchTest(BatchEventsCase):
    """A row whose depends-on ID is a row of another batch that runs now waits for it.

    The batch A runs in the implementer account and B in the spec account, each in the
    background, and each looks at origin every half second while a row waits.
    """

    LOOK = "0.5"

    def setUp(self):
        super().setUp()
        self.go = self.tmp / "go"

    def start(self, name, *rows):
        return self.start_batch(name, *rows, JIG_BATCH_LOOK=self.LOOK)

    def text(self, output):
        return output.read_text(encoding="utf-8")

    def finish(self, process, output, code):
        """Wait for the background batch to end and check its exit code."""
        try:
            process.wait(timeout=LIMIT)
        except subprocess.TimeoutExpired:
            self.fail(f"the batch did not end within {LIMIT} s:\n{self.text(output)}")
        self.assertEqual(process.returncode, code, self.text(output))

    def b1_runs(self):
        """Start the batch B with the row b1, which runs until the file go is written."""
        self.wait_until("b1", self.go, "go")
        b, b_path, b_output = self.start("b.tsv", self.spec_row("b1"))
        self.until(lambda: "start b1" in self.calls(), "the start of b1")
        return b, b_path, b_output

    def test_a_row_waits_while_the_row_of_another_batch_runs_and_starts_after_its_close(self):
        # a1 depends on b1 of B. While b1 runs, a1 does not start, and A keeps its
        # account file. Once B closes b1 OK, a1 starts and A ends with 0.
        b, b_path, b_output = self.b1_runs()
        a, _, a_output = self.start("a.tsv", self.row("a1", depends="b1"))
        self.until(lambda: f"waits a1: its depends-on ID b1 is a row of the running batch "
                           f"{b_path}" in self.text(a_output), "the wait of a1")
        time.sleep(QUIET)
        self.assertNotIn("start a1", self.calls())
        self.assertTrue((self.batch_dir / "jig-implementer").exists())
        self.assertIsNone(a.poll())
        self.go.write_text("go", encoding="utf-8")
        self.finish(b, b_output, 0)
        self.finish(a, a_output, 0)
        calls = self.calls()
        self.assertLess(calls.index("close b1"), calls.index("start a1"), calls)
        self.assertIn("close a1", calls)

    def test_a_row_with_no_report_beside_a_waiting_row_stops_the_batch(self):
        # a1 waits for b1 of B, which runs on, and a2 runs beside it. a2 is in a third
        # account, because the batch passes over a row whose account is busy, and such
        # a row does not count as waiting. The wait of a2 sees that a2 stopped with no
        # report only after 2 seconds of its own life, as the real jig wait needs its
        # quiet time, while A looks at origin every half second. Those looks leave the
        # wait alone: it runs once and stops A with the code of a unit that stopped
        # without a report while b1 still runs, and A prints no line that it ended the
        # wait for a look at origin.
        b, _, b_output = self.b1_runs()
        self.control("sleep/wait-a2", " ".join(["2"] * 10))
        self.control("codes/wait-a2", "9")
        a, _, a_output = self.start("a.tsv", self.row("a1", depends="b1"),
                                    self.row("a2", account="reviewer"))
        self.finish(a, a_output, 8)
        output = self.text(a_output)
        self.assertIn("a2: the unit stopped without a report", output)
        self.assertNotIn("for a look at origin", output)
        calls = self.calls()
        self.assertEqual(calls.count("wait a2"), 1, calls)
        self.assertNotIn("ended wait a2", calls)
        self.assertNotIn("close b1", calls)
        self.assertNotIn("start a1", calls)
        self.go.write_text("go", encoding="utf-8")
        self.finish(b, b_output, 0)

    def test_a_row_does_not_start_when_the_row_it_waits_for_ends_not_ok(self):
        # b1 reports NEEDS SPEC, so B frees its account and ends with 13. a1 then
        # waits for no running batch and does not start, and A ends with 13 too.
        self.control("status-b1", "NEEDS_SPEC:_IQ-1")
        b, _, b_output = self.b1_runs()
        a, _, a_output = self.start("a.tsv", self.row("a1", depends="b1"))
        self.until(lambda: "waits a1" in self.text(a_output), "the wait of a1")
        self.go.write_text("go", encoding="utf-8")
        self.finish(b, b_output, 13)
        self.finish(a, a_output, 13)
        self.assertIn("not started a1: its depends-on ID b1 is not closed OK",
                      self.text(a_output))
        self.assertNotIn("start a1", self.calls())

    def test_an_id_of_no_running_batch_gives_the_line_not_started_at_once(self):
        # x9 is a row of no batch and not closed OK. A does not wait for B, which runs
        # on, and ends at once with 13.
        b, _, b_output = self.b1_runs()
        a, _, a_output = self.start("a.tsv", self.row("a1", depends="x9"))
        self.finish(a, a_output, 13)
        self.assertIn("not started a1: its depends-on ID x9 is not closed OK",
                      self.text(a_output))
        self.assertIsNone(b.poll())
        self.go.write_text("go", encoding="utf-8")
        self.finish(b, b_output, 0)

    def test_two_batches_whose_rows_wait_for_each_other_each_start_neither_row(self):
        # a1 depends on b1 and b1 on a1. Both batches have made their account files
        # before either looks at origin, because the test holds the lock of the clone
        # until then. Each writes its own line of the cycle, starts its other row, and
        # ends with 13 once that row is done.
        holder = hold_clone_lock(self, self.base_env(), project="jig")
        self.wait_until("a2", self.go, "go")
        self.wait_until("b2", self.go, "go")
        a, a_path, a_output = self.start("a.tsv", self.row("a1", depends="b1"),
                                         self.row("a2"))
        b, b_path, b_output = self.start("b.tsv", self.spec_row("b1", depends="a1"),
                                         self.spec_row("b2"))
        self.until(lambda: (self.batch_dir / "jig-implementer").exists()
                   and (self.batch_dir / "jig-specwriter").exists(), "both account files")
        holder.kill()
        self.until(lambda: "start a2" in self.calls() and "start b2" in self.calls(),
                   "the starts of a2 and b2")
        self.go.write_text("go", encoding="utf-8")
        self.finish(a, a_output, 13)
        self.finish(b, b_output, 13)
        self.assertIn(f"not started a1: its depends-on ID b1 of the running batch {b_path} "
                      f"waits for this batch", self.text(a_output))
        self.assertIn(f"not started b1: its depends-on ID a1 of the running batch {a_path} "
                      f"waits for this batch", self.text(b_output))
        self.assertNotIn("start a1", self.calls())
        self.assertNotIn("start b1", self.calls())

    def test_a_wait_for_a_row_that_waits_for_a_row_that_ended_not_ok_is_no_wait(self):
        # b1 of B depends on a0 of A, and a1 of A on b1. a0 reports NEEDS SPEC, so b1
        # can never be closed OK while A runs, and B would wait for A as long as A
        # waits for B. A sees this, does not start a1 and ends; then a0 is a row of no
        # running batch, and B does not start b1 and ends too.
        self.control("status-a0", "NEEDS_SPEC:_IQ-1")
        self.wait_until("a0", self.go, "go")
        a, _, a_output = self.start("a.tsv", self.row("a0"), self.row("a1", depends="b1"))
        self.until(lambda: "start a0" in self.calls(), "the start of a0")
        b, b_path, b_output = self.start("b.tsv", self.spec_row("b1", depends="a0"))
        self.until(lambda: "waits b1" in self.text(b_output), "the wait of b1")
        self.go.write_text("go", encoding="utf-8")
        self.finish(a, a_output, 13)
        self.finish(b, b_output, 13)
        self.assertIn(f"not started a1: its depends-on ID b1 of the running batch {b_path} "
                      f"waits for this batch", self.text(a_output))
        self.assertIn("not started b1: its depends-on ID a0 is not closed OK",
                      self.text(b_output))
        self.assertNotIn("start a1", self.calls())
        self.assertNotIn("start b1", self.calls())

    def test_a_batch_file_of_another_batch_that_cannot_be_read_gives_no_rows(self):
        # The account file names a running jig batch whose batch file is gone, so b1
        # is a row of no running batch: a1 does not start, and A ends with 13.
        pid = self.another_batch()
        (self.batch_dir / "jig-specwriter").write_text(f"{pid} {self.tmp / 'gone.tsv'}\n",
                                                       encoding="utf-8")
        result = self.batch(self.row("a1", depends="b1"), JIG_BATCH_LOOK=self.LOOK)
        self.assertEqual(result.returncode, 13, result.stdout + result.stderr)
        self.assertIn("not started a1: its depends-on ID b1 is not closed OK", result.stdout)
        self.assertEqual(self.calls(), [])


class BatchHoldEndPointTest(BatchEventsCase):
    """jig unhold --until <ID> writes an end point that jig batch carries out at the
    report OK of that ID."""

    def unhold_until(self, unit):
        (self.hold_dir / "jig").write_text("held 2026-12-01T10:00:00+00:00\n")
        unhold = run([self.tree / "libexec" / "jig-unhold", "jig", "--until", unit],
                     env=self.base_env(JIG_HOLD_DIR=str(self.hold_dir)))
        self.assertEqual(unhold.returncode, 0, unhold.stderr)
        self.assertFalse((self.hold_dir / "jig").exists())

    def test_the_report_ok_that_the_end_point_names_holds_before_the_next_start(self):
        # At the report OK of u7 the batch holds the project before u8 starts, takes
        # the end point away, appends the event line, and stops as at a hold.
        self.unhold_until("u7")
        result = self.batch(self.row("u7"), self.row("u8"))
        self.assert_stopped(result, 5, "jig is held")
        self.assertEqual(self.calls(), self.one_unit("u7"))
        line = (self.hold_dir / "jig").read_text(encoding="utf-8")
        self.assertRegex(line, r"^held \S+ at the end point hold-at-ok u7\n$")
        self.assertFalse((self.srv / "hold" / "jig.until").exists())
        self.assertIn("hold: jig held: u7 reported OK", self.event_lines())
        self.assertIn("hold: jig held: u7 reported OK", result.stdout)

    def test_the_report_of_another_row_or_not_ok_leaves_the_end_point(self):
        # u7 reports NEEDS SPEC and u8 reports OK; the end point names u7, so nothing
        # is held and the end point stays for the loop.
        self.unhold_until("u7")
        self.control("status-u7", "NEEDS_SPEC:_IQ-1")
        result = self.batch(self.row("u7"), self.row("u8"))
        self.assertEqual(result.returncode, 13, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u7") + self.one_unit("u8"))
        self.assertFalse((self.hold_dir / "jig").exists())
        self.assertTrue((self.srv / "hold" / "jig.until").exists())


class BatchDependsTest(BatchCase):

    def test_needs_spec_blocks_only_the_rows_that_depend_on_it(self):
        # The first unit reports NEEDS SPEC. The second names it and is blocked, the
        # fourth names the second and is blocked too; the third runs. The batch ends
        # with the code for rows left.
        self.control("status-u1", "NEEDS_SPEC:_IQ-1")
        result = self.batch(self.row("u1"), self.row("u2", depends="u1"), self.row("u3"),
                            self.row("u4", depends="u3,u2"))
        self.assertEqual(result.returncode, 13, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u1") + self.one_unit("u3"))
        self.assertIn("blocked u2: u1 reported NEEDS SPEC", result.stdout)
        self.assertIn("blocked u4: u2 did not run", result.stdout)
        self.assertIn("not OK: u1 u2 u4", result.stdout)

    def test_a_batch_left_with_only_blocked_rows_ends_with_its_own_code(self):
        # After the NEEDS SPEC report, the only row left depends on it.
        self.control("status-u1", "NEEDS_SPEC:_IQ-2")
        result = self.batch(self.row("u1"), self.row("u2", depends="u1"))
        self.assertEqual(result.returncode, 13, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u1"))
        self.assertIn("stop: no runnable row remains", result.stdout)

    def test_ok_with_a_note_of_partial_is_ok_and_its_dependent_runs(self):
        # jig reads no note after "OK:", so "OK: partial" is OK and the dependent starts.
        self.control("status-u1", "OK:_partial")
        result = self.batch(self.row("u1"), self.row("u2", depends="u1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u1") + self.one_unit("u2"))

    def test_a_unit_of_an_earlier_batch_closed_ok_counts_as_ok(self):
        # e1 was closed OK with its report filled in an earlier batch, so u1 runs.
        # e2 was closed OK but its report was never filled, so u2 does not start.
        self.earlier_unit("e1")
        self.earlier_unit("e2", report=False)
        result = self.batch(self.row("u1", depends="e1"), self.row("u2", depends="e2"))
        self.assertEqual(result.returncode, 13, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u1"))
        self.assertIn("not started u2: its depends-on ID e2 is not closed OK", result.stdout)


class BatchStoppedTest(BatchEventsCase):
    """A row whose report says STOPPED: the unit stopped with steps left."""

    def restart(self, unit, start):
        return f"batch: {self.path} restart: {unit} reported STOPPED; start {start} of 3"

    def test_a_row_that_stops_once_starts_again_at_once_and_then_its_dependent_runs(self):
        # u1 reports STOPPED, then OK. Its worker is closed before the second start,
        # with the same prompt and expected minutes, before u2 of the file; u3, which
        # depends on u1, runs after the OK. One restart line goes to the event file.
        self.control("status-u1", "STOPPED:_context_limit OK:_done")
        result = self.batch(self.row("u1", minutes="45"), self.row("u2"),
                            self.row("u3", depends="u1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls()[:9], self.one_unit("u1") * 2 + ["start u2"])
        self.assertIn("start u3", self.calls())
        starts = [line for line in self.start_lines() if line.startswith("start u1 ")]
        self.assertEqual(len(starts), 2)
        for line in starts:
            self.assertIn(f"prompt={self.prompts}/u1.md --expected=45 progress=1/3 u1", line)
        self.assertEqual(self.event_lines(), [self.restart("u1", 2),
                                              f"batch: {self.path} ended: 0"])
        self.assertIn(self.restart("u1", 2), result.stdout)

    def test_a_row_that_stops_three_times_blocks_its_dependent_and_others_run(self):
        # u1 reports STOPPED at each of its 3 starts: 2 restart lines, then the line
        # not OK. u2 depends on it and never starts; u3 still runs; the batch ends 13.
        self.control("status-u1", "STOPPED:_a STOPPED:_b STOPPED:_c OK:_never")
        result = self.batch(self.row("u1"), self.row("u2", depends="u1"), self.row("u3"))
        self.assertEqual(result.returncode, 13, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u1") * 3 + self.one_unit("u3"))
        self.assertEqual(self.event_lines(), [
            self.restart("u1", 2), self.restart("u1", 3),
            f"batch: {self.path} not OK: u1 reported STOPPED 3 times; its dependents "
            f"are blocked",
            f"batch: {self.path} ended: 13"])
        self.assertIn("blocked u2: u1 reported STOPPED 3 times", result.stdout)
        self.assertIn("not OK: u1 u2", result.stdout)

    def test_a_rerun_starts_a_row_whose_last_end_was_stopped_and_counts_from_one(self):
        # After 3 STOPPED reports the row is not closed OK, so the same file starts it
        # again, with 3 starts again; this time it reports OK and its dependent runs.
        self.control("status-u1", "STOPPED:_a STOPPED:_b STOPPED:_c")
        rows = (self.row("u1"), self.row("u2", depends="u1"))
        self.assertEqual(self.batch(*rows).returncode, 13)
        (self.fake / "calls").unlink()
        self.control("status-u1", "STOPPED:_d STOPPED:_e OK:_done")
        again = self.batch(*rows)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(self.calls(), self.one_unit("u1") * 3 + self.one_unit("u2"))

    def test_a_hold_before_a_start_again_stops_the_batch(self):
        # The first start of u1 stops, and the hold comes at its report: the batch
        # starts u1 no second time, and neither u2, and names u1 in its stop line.
        self.control("status-u1", "STOPPED:_a OK:_done")
        self.control("hold-after-u1", "")
        result = self.batch(self.row("u1"), self.row("u2"))
        self.assert_stopped(result, 5, "u1 did not start")
        self.assertEqual(self.calls(), self.one_unit("u1"))
        self.assertEqual(self.event_lines(), [f"batch: {self.path} ended: 5"])


class BatchFindingsTest(BatchCase):
    """Rows of kind pre-check and review, and the stops on their findings files."""

    def checked_unit(self):
        # A pre-check row first, then the unit it checks, which waits for it.
        return self.row("c1", kind="pre-check"), self.row("u1", depends="c1", kind="unit")

    def reviewed_unit(self):
        # A unit, the review of it, then a unit that does not depend on either.
        return (self.row("u1", kind="unit"), self.row("r1", depends="u1", kind="review"),
                self.row("u2", kind="unit"))

    def test_a_pre_check_with_a_must_fix_finding_stops_the_batch_before_its_unit(self):
        # The pre-check reports OK with one must-fix finding: the batch stops with the
        # findings code, and the unit it checks never starts.
        self.control("findings-c1", MUST_FIX)
        result = self.batch(*self.checked_unit())
        self.assert_stopped(result, 15, "pre-check row c1: 1 must-fix and 0 should-fix "
                                        "findings in impl/log/c1-findings.md")
        self.assertEqual(self.calls(), self.one_unit("c1"))

    def test_a_pre_check_with_a_should_fix_finding_stops_the_batch_before_its_unit(self):
        # Should-fix findings alone stop the batch after a pre-check too.
        self.control("findings-c1", SHOULD_FIX)
        result = self.batch(*self.checked_unit())
        self.assert_stopped(result, 15, "pre-check row c1: 0 must-fix and 2 should-fix")
        self.assertEqual(self.calls(), self.one_unit("c1"))

    def test_a_review_with_only_should_fix_findings_lets_the_batch_go_on(self):
        # A review stops the batch on must-fix findings only, so the next unit starts.
        self.control("findings-r1", SHOULD_FIX)
        result = self.batch(*self.reviewed_unit())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("u1") + self.one_unit("r1") +
                         self.one_unit("u2"))
        self.assertIn("findings of review row r1: 0 must-fix and 2 should-fix",
                      result.stdout)

    def test_a_review_with_a_finding_in_a_table_row_stops_the_batch_at_its_line(self):
        # The review writes its must-fix finding as a table row, which the count does
        # not read: the batch stops with the findings code and names line 3, and the
        # unit after the review does not start.
        self.control("findings-r1", TABLE_ROW)
        result = self.batch(*self.reviewed_unit())
        self.assert_stopped(result, 15, "review row r1: line 3 of impl/log/r1-findings.md "
                                        "holds a finding that jig cannot count")
        self.assertEqual(self.calls(), self.one_unit("u1") + self.one_unit("r1"))

    def test_a_pre_check_without_a_findings_file_stops_the_batch(self):
        # The pre-check reports OK but commits no findings file: the batch stops with
        # its own code and names the missing path; the checked unit does not start.
        result = self.batch(*self.checked_unit())
        self.assert_stopped(result, 16, "pre-check row c1: no impl/log/c1-findings.md "
                                        "on origin/")
        self.assertEqual(self.calls(), self.one_unit("c1"))

    def test_a_review_without_a_findings_file_stops_the_batch(self):
        # The same holds for a review: no findings file, no next unit.
        result = self.batch(*self.reviewed_unit())
        self.assert_stopped(result, 16, "review row r1: no impl/log/r1-findings.md")
        self.assertEqual(self.calls(), self.one_unit("u1") + self.one_unit("r1"))

    def test_a_rerun_of_the_same_file_stops_again_at_the_skipped_pre_check(self):
        # After a stop on findings the pre-check is closed OK. A rerun of the same
        # file skips it, reads its findings again and stops, so the checked unit
        # still does not start.
        self.control("findings-c1", MUST_FIX)
        rows = self.checked_unit()
        self.assert_stopped(self.batch(*rows), 15, "pre-check row c1")
        (self.fake / "calls").unlink()
        again = self.batch(*rows)
        self.assert_stopped(again, 15, "pre-check row c1: 1 must-fix and 0 should-fix")
        self.assertIn("skipped pre-check c1: closed OK already", again.stdout)
        self.assertEqual(self.calls(), [])

    def test_a_rerun_of_the_same_file_stops_again_at_the_skipped_review(self):
        # The same rerun with a review that had a must-fix finding: the unit before it
        # and the review are skipped, and the batch stops at the review.
        self.control("findings-r1", MUST_FIX)
        rows = self.reviewed_unit()
        self.assert_stopped(self.batch(*rows), 15, "review row r1")
        (self.fake / "calls").unlink()
        again = self.batch(*rows)
        self.assert_stopped(again, 15, "review row r1: 1 must-fix")
        self.assertIn("skipped review r1: closed OK already", again.stdout)
        self.assertEqual(self.calls(), [])

    def test_a_stop_on_findings_closes_the_worker_that_reported_before_the_exit(self):
        # With a close delay, the batch stops on the findings first and then waits to
        # close the pre-check's worker before it exits.
        self.control("findings-c1", MUST_FIX)
        result = self.batch(*self.checked_unit(), delay=str(CLOSE_DELAY))
        self.assert_stopped(result, 15, "pre-check row c1")
        self.assertEqual(self.calls(), self.one_unit("c1"))
        lines = result.stdout.splitlines()
        stop = next(index for index, line in enumerate(lines) if " stop: " in line)
        closed = next(index for index, line in enumerate(lines)
                      if "closed c1 in implementer" in line)
        self.assertLess(stop, closed, result.stdout)

    def test_the_progress_file_counts_the_rows_of_every_kind(self):
        # A pre-check, its unit and a review of that unit: each start sees its place
        # among all three rows, and each kind starts with the role of its prompt.
        self.control("findings-c1", INFO_ONLY)
        self.control("findings-r1", NO_FINDING)
        result = self.batch(self.row("c1", kind="pre-check"),
                            self.row("u1", depends="c1", kind="unit"),
                            self.row("r1", depends="u1", kind="review", role="rev"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), self.one_unit("c1") + self.one_unit("u1") +
                         self.one_unit("r1"))
        starts = self.start_lines()
        self.assertTrue(starts[0].endswith("progress=1/3 c1"), starts[0])
        self.assertTrue(starts[1].endswith("progress=2/3 u1"), starts[1])
        self.assertTrue(starts[2].endswith("progress=3/3 r1"), starts[2])
        self.assertIn("role=rev", starts[2])
        self.assertIn("started pre-check c1 (1/3) in implementer", result.stdout)
        self.assertIn("started review r1 (3/3) in implementer", result.stdout)


class FindingsCountTest(unittest.TestCase):
    """The count of a findings file, taken in this process from the file's lines. The
    tests of BatchFindingsTest show how a pre-check and a review act on such a count."""

    def test_each_findings_text_gives_the_count_that_decides_its_stop(self):
        # Each text gives its must-fix count, its should-fix count and the line of the
        # first finding that cannot be counted. Info findings with a heading quoted in
        # the middle of a line, a file that says there is no finding, and an info
        # finding with prose that names the classes count nothing, so the row goes on.
        # A heading of another form is a finding that cannot be counted, on line 3, and
        # stops the batch there. A must-fix finding stops the batch after a review.
        batch = load_batch()
        for name, text, count in (("only info findings", INFO_ONLY, (0, 0, None)),
                                  ("no finding", NO_FINDING, (0, 0, None)),
                                  ("a heading of another form", OTHER_HEADING, (0, 0, 3)),
                                  ("info and prose", INFO_AND_PROSE, (0, 0, None)),
                                  ("a must-fix finding", MUST_FIX, (1, 0, None))):
            with self.subTest(name):
                self.assertEqual(batch.count_findings(text.splitlines()), count)


class BatchFileTest(BatchCase):

    def assert_refused(self, result, text):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(text, result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.batch_dir / "jig").exists())

    def test_a_bad_row_is_refused_before_any_start(self):
        # Each case puts a good row first and a bad one second, and expects the
        # refusal to name line 2.
        good = self.row("u1")
        self.prompt("u2")
        cases = {
            "3 columns": "u2\t~/ws/prompts/jig/u2.md\t30",
            "where the rows before have 4": self.row("u2", kind="unit"),
            "bad ID": self.row("U-2"),
            "u1 appears twice": self.row("u1"),
            "not ~/ws/prompts/jig/u2.md": "u2\t~/ws/prompts/other/u2.md\t30\t-",
            "not a positive integer": self.row("u2", minutes="0"),
            "'x'": self.row("u2", minutes="x"),
            "bad depends-on ID ''": self.row("u2", depends="u1,"),
            "u2 depends on itself": self.row("u2", depends="u2"),
        }
        for text, bad in cases.items():
            with self.subTest(text):
                result = self.batch(good, bad)
                self.assert_refused(result, "line 2: ")
                self.assertIn(text, result.stderr)
        with self.subTest("unknown kind"):
            result = self.batch(self.row("u1", kind="unit"), self.row("u2", kind="job"))
            self.assert_refused(result, "line 2: unknown kind 'job'")

    def test_a_pre_check_row_that_no_unit_names_is_refused_before_any_start(self):
        # A pre-check that no unit row waits for is refused, also when only a review
        # row names it.
        cases = {
            "no row names it": (self.row("u1", kind="unit"),
                                self.row("c1", kind="pre-check")),
            "only a review names it": (self.row("u1", kind="unit"),
                                       self.row("c1", kind="pre-check"),
                                       self.row("r1", depends="c1,u1", kind="review")),
        }
        for name, rows in cases.items():
            with self.subTest(name):
                self.assert_refused(self.batch(*rows), "line 2: the pre-check row c1 is "
                                    "among the depends-on IDs of no row of kind unit")

    def test_a_review_row_that_names_no_unit_is_refused_before_any_start(self):
        # A review must name a unit row of the same file: naming none, only a
        # pre-check, or only a unit of an earlier batch is refused.
        self.earlier_unit("u0")
        checked = (self.row("c1", kind="pre-check"), self.row("u1", depends="c1", kind="unit"))
        cases = {
            "it names nothing": self.row("r1", kind="review"),
            "it names a pre-check": self.row("r1", depends="c1", kind="review"),
            "it names an earlier unit": self.row("r1", depends="u0", kind="review"),
        }
        for name, review in cases.items():
            with self.subTest(name):
                self.assert_refused(self.batch(*checked, review), "line 3: the review row "
                                    "r1 names no row of kind unit among its depends-on IDs")

    def test_a_pre_check_or_review_in_another_account_than_its_unit_is_refused(self):
        # The account comes from each prompt's first line; a pre-check or review row
        # whose account differs from that of a unit it belongs to is refused.
        cases = {
            "pre-check": ((self.row("c1", kind="pre-check", account="specwriter",
                                    role="spec"),
                           self.row("u1", depends="c1", kind="unit")),
                          "line 1: the pre-check row c1 runs in specwriter, but the unit "
                          "u1 it belongs to runs in implementer"),
            "review": ((self.row("u1", kind="unit"),
                        self.row("u2", kind="unit", account="specwriter", role="spec"),
                        self.row("r1", depends="u1,u2", kind="review")),
                       "line 3: the review row r1 runs in implementer, but the unit u2 it "
                       "belongs to runs in specwriter"),
        }
        for name, (rows, text) in cases.items():
            with self.subTest(name):
                self.assert_refused(self.batch(*rows), text)

    def test_a_file_with_a_pre_check_row_has_five_columns_in_every_row(self):
        # A unit row of 4 columns after a pre-check row of 5 is refused.
        rows = (self.row("c1", kind="pre-check"), self.row("u1", depends="c1"))
        self.assert_refused(self.batch(*rows), "line 2: 4 columns, where the rows before "
                                               "have 5")

    def test_six_units_with_a_pre_check_each_are_not_refused(self):
        # Pre-check rows do not count toward the 6 units: twelve rows pass the file
        # check, and the hold set beforehand stops the batch before the first start.
        rows = []
        for number in range(1, 7):
            rows.append(self.row(f"c{number}", kind="pre-check"))
            rows.append(self.row(f"u{number}", depends=f"c{number}", kind="unit"))
        (self.hold_dir / "jig").write_text("held", encoding="utf-8")
        result = self.batch(*rows)
        self.assert_stopped(result, 5, "jig is held")
        self.assertEqual(self.calls(), [])
        more = rows + [self.row("c7", kind="pre-check"),
                       self.row("u7", depends="c7", kind="unit")]
        self.assert_refused(self.batch(*more), "line 14: more than 6 rows of kind unit")

    def test_the_help_text_names_the_findings_file_and_every_exit_code(self):
        # jig batch --help shows the row kinds, the findings file and the codes of the
        # two stops on findings.
        result = run([self.tree / "libexec" / "jig-batch", "--help"], env=self.base_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("pre-check", "review", "impl/log/<ID>-findings.md",
                     "### F-<n> must-fix", "### F-<n> should-fix", " 15  ", " 16  "):
            self.assertIn(text, result.stdout)

    def test_more_than_six_units_are_refused_before_any_start(self):
        rows = [self.row(f"u{number}") for number in range(1, 8)]
        self.assert_refused(self.batch(*rows), "line 7: more than 6 rows of kind unit")

    def test_comments_and_blank_lines_are_skipped(self):
        # A comment and a blank line do not count as rows, and the line numbers of
        # a refusal still count them.
        result = self.batch("# the next row runs", "", self.row("u1"), "u2\tx")
        self.assert_refused(result, "line 4: 2 columns")

    def test_a_prompt_with_an_unreadable_first_line_is_refused_before_any_start(self):
        rows = (self.row("u1"), self.row("u2"))
        (self.prompts / "u2.md").write_text("no first line\n", encoding="utf-8")
        self.assert_refused(self.batch(*rows), "line 2: prompt: ")

    def test_a_usage_error_exits_2(self):
        result = run([self.tree / "libexec" / "jig-batch", "jig"], env=self.base_env())
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("usage: jig batch", result.stderr)


class BatchExpectedTest(BatchCase):
    """The tree holds the real jig wait in place of its double, so the batch waits on a
    lock in the lock directory and polls the fixture screen, as it does for a unit."""

    # Short polls.
    FAST_WAIT = {"JIG_WAIT_POLL": str(POLL)}

    def setUp(self):
        super().setUp()
        shutil.copy(ROOT / "libexec" / "jig-wait", self.tree / "libexec" / "jig-wait")
        self.set_screen("implementer", NORMAL_SCREEN)
        # The state file that the hooks keep while a tool call runs, so the wait waits on.
        state = self.account("implementer") / "ws" / "reviews" / "jig" / "u1-state"
        state.parent.mkdir(parents=True)
        now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        state.write_text(f"busy Bash {now}\n", encoding="utf-8")

    def lock_started(self, seconds_ago, expected):
        start = datetime.datetime.now().astimezone() - datetime.timedelta(seconds=seconds_ago)
        self.write_lock(session="jig-impl-u1", start=start, expected=expected)
        return start

    def start_batch(self):
        """Start a batch of one unit and return once its jig wait has polled the screen."""
        path = self.tmp / "batch.tsv"
        path.write_text(self.row("u1") + "\n", encoding="utf-8")
        env = self.base_env(DOUBLE_CLONE=str(self.seed), JIG_HOLD_DIR=str(self.hold_dir),
                            JIG_BATCH_CLOSE_DELAY="0", **self.FAST_WAIT)
        process = subprocess.Popen([self.tree / "libexec" / "jig-batch", "jig", path],
                                   env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True)
        self.addCleanup(self.stop, process)
        if not wait_for(self.ssh_targets):
            self.fail("the jig wait of the batch never polled the screen")
        return process

    def stop(self, process):
        if process.poll() is None:
            process.kill()
        process.communicate()

    def finish(self, process):
        try:
            out, err = process.communicate(timeout=LIMIT)
        except subprocess.TimeoutExpired:
            self.fail("the batch did not end")
        return subprocess.CompletedProcess(process.args, process.returncode, out, err)

    def test_a_shorter_expected_time_stops_a_running_batch_on_the_timeout(self):
        # The unit started 4 minutes ago with 5 expected, so the batch waits on. jig
        # wait --expected 1 makes the timeout 3 minutes from the start, already past:
        # the batch's own jig wait reads the new value, and the batch stops with its
        # timeout code before any report or close.
        self.lock_started(240, 5)
        batch = self.start_batch()
        result = self.tool("wait", "jig", "u1", "--expected", "1", **self.FAST_WAIT)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assert_stopped(self.finish(batch), 7, "u1: the timeout of 3x the expected time")
        self.assertEqual(self.calls(), ["start u1"])

    def test_a_longer_expected_time_keeps_a_running_batch_past_the_old_timeout(self):
        # The unit started a little less than 3 minutes ago with 1 expected, so the
        # timeout comes soon, but only after the batch has started and a second jig
        # wait has set 30 minutes, five steps that a busy host can each delay. The
        # batch still waits after the old timeout: its jig wait goes on polling the
        # screen through ssh, which a wait that ended on the timeout would not. When
        # the report lands it reports and closes the unit as usual.
        start = self.lock_started(180 - 5 * BUSY_DELAY, 1)
        batch = self.start_batch()
        setter = subprocess.Popen(
            [ROOT / "libexec" / "jig-wait", "jig", "u1", "--expected", "30"],
            env=self.base_env(**self.FAST_WAIT), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop, setter)
        expected = self.lock_dir / "jig-implementer.expected"
        self.assertTrue(wait_for(lambda: expected.read_text(encoding="utf-8") == "30\n"),
                        "the new value was never written")
        # From here on only the batch's jig wait calls ssh.
        self.stop(setter)
        old_timeout = start + datetime.timedelta(minutes=3)
        self.assertLess(datetime.datetime.now().astimezone(), old_timeout,
                        "the new value came after the old timeout")
        time.sleep(max(0.0, (old_timeout - datetime.datetime.now().astimezone())
                       .total_seconds()))
        calls = len(self.ssh_targets())
        polled = wait_for(lambda: len(self.ssh_targets()) >= calls + 10)
        self.assertTrue(polled and batch.poll() is None, "the batch stopped on the old timeout")
        log = self.seed / "impl" / "log"
        log.mkdir(parents=True, exist_ok=True)
        (log / "u1-report.md").write_text("OK: done\n", encoding="utf-8")
        self.ok(["git", "-C", self.seed, "add", "-A"])
        self.push_subject("log: u1")
        result = self.finish(batch)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), ["start u1", "report u1", "close u1"])


class BatchEventTest(BatchEventsCase):
    """The lines that jig batch appends to the orchestrator's event file. No supervisor
    loop runs in these tests, so each line comes from jig batch itself."""

    def test_a_refused_batch_file_gives_one_refused_line_with_the_reason(self):
        # The second row is malformed: nothing starts, and the one line holds the
        # reason that the batch prints.
        self.prompt("u2")
        result = self.batch(self.row("u1"), "u2\t~/ws/prompts/jig/u2.md\t30")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.event_lines(), [
            f"batch: {self.path} refused: {self.path} line 2: 3 columns, not 4 or 5"])

    def test_a_tab_or_a_newline_in_a_field_becomes_a_space(self):
        path = self.tmp / "two\tlines\n.tsv"
        result = run([self.tree / "libexec" / "jig-batch", "jig", path], env=self.base_env())
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        shown = str(path).replace("\t", " ").replace("\n", " ")
        [line] = self.event_lines()
        self.assertTrue(line.startswith(f"batch: {shown} refused: cannot read {shown}: "), line)

    def test_a_batch_whose_rows_all_run_gives_one_line_ended_0(self):
        result = self.batch(self.row("u1"), self.row("u2"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.event_lines(), [f"batch: {self.path} ended: 0"])

    def test_a_batch_that_stops_gives_one_line_with_its_exit_code(self):
        self.control("status-u1", "NEEDS_ERIC:_a_choice")
        result = self.batch(self.row("u1"), self.row("u2"))
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(self.event_lines(), [f"batch: {self.path} ended: 3"])

    def test_sigterm_gives_one_line_ended_143(self):
        # The batch is in the jig wait of its first row when SIGTERM comes: it ends the
        # wait, exits 143 and says so in its one line.
        self.control("sleep/wait-u1", str(LIMIT))
        self.path.write_text(self.row("u1") + "\n", encoding="utf-8")
        env = self.base_env(DOUBLE_CLONE=str(self.seed), JIG_HOLD_DIR=str(self.hold_dir),
                            JIG_BATCH_CLOSE_DELAY="0")
        process = subprocess.Popen([self.tree / "libexec" / "jig-batch", "jig", self.path],
                                   env=env, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.assertTrue(wait_for(lambda: "wait u1" in self.calls()), "the wait never began")
        process.terminate()
        self.assertEqual(process.wait(timeout=LIMIT), 143)
        self.assertEqual(self.event_lines(), [f"batch: {self.path} ended: 143"])

    def test_with_no_orch_directory_a_line_on_stderr_and_the_same_exit_code(self):
        self.orch.rmdir()
        result = self.batch(self.row("u1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [line] = result.stderr.splitlines()
        self.assertIn(f"cannot append to {self.orch / 'events.log'}", line)
        self.assertTrue(line.endswith(f"batch: {self.path} ended: 0"), line)
        self.assertFalse(self.orch.exists())
