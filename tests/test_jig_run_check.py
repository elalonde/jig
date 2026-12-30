import contextlib
import io
import os
import pathlib
import pwd
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import unittest

from tests.support import (LIMIT, POLL, QUIET, ROOT, SHORT_CAP, SteppedClock,
                           TempTestCase, group_members, load_tool, run, wait_for)

sys.path.insert(0, str(ROOT / "lib"))

import jig_checks  # noqa: E402

RUN_CHECK = ROOT / "libexec" / "jig-run-check"
ACCOUNT = pwd.getpwuid(os.getuid()).pw_name

# The cap of the quick heavy row, in whole seconds. A test that makes the row wait for
# its slot makes it wait longer than this.
QUICK_CAP = SHORT_CAP

# The rows the tests use, each in the account that runs the tests unless it says so.
ROWS = [
    ("passes", "echo hello from the check", ACCOUNT, "60"),
    ("fails", "echo about to fail; exit 3", ACCOUNT, "60"),
    ("slow", "sleep 60 & echo $! > child.pid; wait", ACCOUNT, "1"),
    ("no-newline", "sleep 1.2; printf 'last words'", ACCOUNT, "60"),
    ("words", "printf '%s\\n'", ACCOUNT, "60"),
    ("where", "pwd", ACCOUNT, "60"),
    ("product", "cat ../jig/marker.txt", ACCOUNT, "60"),
    ("elsewhere", "echo should not run > ran.txt", "someone-else", "60"),
]


# The heavy rows of the slot tests, in both fixture projects. Each writes into the root
# of its -dev clone, so that a test can read when its command ran.
# A build that notes when it starts and ends, and runs until the test creates the file
# go in its root, so that the test, not the speed of the host, decides when it ends.
TIMED = (f"date +%s.%N > started.txt; while [ ! -e go ]; do sleep {POLL}; done; "
         "date +%s.%N > ended.txt")
# The start of the line that a heavy row prints on stderr when it has to wait.
WAITING = "every heavy slot is held, waiting"
HEAVY_ROWS = [
    ("build", TIMED, ACCOUNT, "60", "heavy"),
    ("capped", "sleep 60 & echo $! > child.pid; wait", ACCOUNT, "1", "heavy"),
    ("quick", "sleep 0.2; echo quick ran", ACCOUNT, str(QUICK_CAP), "heavy"),
    ("light-row", "echo light ran", ACCOUNT, "60", "light"),
    ("outer", f"{RUN_CHECK} jig inner", ACCOUNT, "30", "heavy"),
    ("inner", "echo inner ran", ACCOUNT, "30", "heavy"),
    ("stoppable", "echo $$ > sh.pid; sleep 60 & echo $! > child.pid; wait", ACCOUNT, "60",
     "heavy"),
    # The shell's parent is jig run-check itself, so the test can signal it.
    ("light-stoppable",
     "echo $$ > sh.pid; echo $PPID > runner.pid; sleep 60 & echo $! > child.pid; wait",
     ACCOUNT, "60", "light"),
    ("big", "echo should not run > ran.txt", ACCOUNT, "60", "huge"),
    ("six", "echo should not run > ran.txt", ACCOUNT, "60", "heavy", "extra"),
]


def runs(pid):
    """Say whether a process still runs; a zombie has ended and only waits to be reaped."""
    # In a container whose first process does not reap orphans, a killed child stays a
    # zombie, and its /proc entry stays with it.
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


# A child of the shell that marks that it is ready, then sleeps. With "clean" it
# answers SIGTERM by sleeping half a second and then writing the done file, as a check
# that puts things back before it exits; with "ignore" it ignores SIGTERM; with
# "plain" it keeps the default and dies at once.
CHILD = """
import os, pathlib, signal, sys, time
mode, ready, done = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
def clean(_signum, _frame):
    time.sleep(0.5)
    done.write_text("cleaned", encoding="utf-8")
    sys.exit(0)
if mode == "clean":
    signal.signal(signal.SIGTERM, clean)
elif mode == "ignore":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
ready.write_text(str(os.getpid()), encoding="utf-8")
time.sleep(60)
"""


def load_run_check():
    return load_tool(RUN_CHECK)


class KillGroupTest(TempTestCase):
    """The kill of a check's group gives its processes time to clean up, and no more."""

    def setUp(self):
        super().setUp()
        self.module = load_run_check()
        self.child = self.tmp / "child.py"
        self.child.write_text(CHILD, encoding="utf-8")
        self.ready = self.tmp / "ready"
        self.done = self.tmp / "done"

    def start(self, mode):
        """Start the child under sh -c in a group of its own, as a check runs; return both."""
        # The command after the child keeps sh from replacing itself with the child, so
        # the shell stays the head of the group, as with a real row.
        command = " ".join(shlex.quote(str(part)) for part in
                           (sys.executable, self.child, mode, self.ready, self.done))
        process = subprocess.Popen(["sh", "-c", f"{command}; true"], start_new_session=True,
                                   stdin=subprocess.DEVNULL)
        self.addCleanup(self.end, process)
        self.assertTrue(wait_for(lambda: self.ready.exists()
                                 and self.ready.read_text(encoding="utf-8")),
                        "the child never got ready")
        return process, int(self.ready.read_text(encoding="utf-8"))

    def end(self, process):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()

    def kill(self, process):
        """Run kill_group on the process; return the seconds it took."""
        began = time.monotonic()
        self.module.kill_group(process)
        return time.monotonic() - began

    def test_a_child_that_cleans_up_at_sigterm_finishes_before_the_kill_returns(self):
        # The shell at the head of the group dies at once at SIGTERM; the child's cleanup
        # still takes half a second, and must not be cut off by the SIGKILL.
        process, _ = self.start("clean")
        self.kill(process)
        self.assertEqual(self.done.read_text(encoding="utf-8") if self.done.exists() else None,
                         "cleaned")
        self.assertEqual(group_members(process.pid), [])

    def test_a_child_that_ignores_sigterm_is_killed_when_the_grace_ends(self):
        # With a one-second grace, the kill waits that long for a child that ignores
        # SIGTERM, no less and no more, then kills it. The grace counts on a fixture clock
        # that moves a quarter second at each read, so no load moves it: the reads after
        # the first, which starts the count, must span the grace exactly.
        self.module.GRACE_SECONDS = 1
        clock = self.module.clock = SteppedClock(0.25)
        process, child = self.start("ignore")
        self.kill(process)
        self.assertEqual((clock.reads - 1) * clock.step, 1.0)
        self.assertTrue(wait_for(lambda: not runs(child)),
                        "the child that ignored SIGTERM still runs")

    def test_a_stop_of_the_host_in_the_grace_does_not_cut_the_cleanup_off(self):
        # The grace is 1 s, and the first step after SIGTERM is a jump of 31 s. After it,
        # each read moves the fixture clock so little that the rest of the grace lasts
        # the time limit of a test in polls of the kill, longer than the child's cleanup
        # of half a second takes on a busy host. The cleanup must still finish, and the
        # jump is named; a kill that counted the jump would cut the cleanup off at once.
        self.module.GRACE_SECONDS = 1
        step = self.module.GRACE_SECONDS * self.module.POLL_SECONDS / LIMIT
        self.module.clock = SteppedClock(step, 2, 31.0)
        process, _ = self.start("clean")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.kill(process)
        self.assertEqual(self.done.read_text(encoding="utf-8") if self.done.exists() else None,
                         "cleaned")
        self.assertIn(FREEZE_LINE, stderr.getvalue())

    def test_a_group_that_ends_at_sigterm_is_not_kept_waiting_for_the_grace(self):
        # Every process of the group dies at SIGTERM, so the kill returns at once and
        # does not sit out the grace, here the time limit of a test, which a busy host
        # cannot use up.
        self.module.GRACE_SECONDS = LIMIT
        process, child = self.start("plain")
        took = self.kill(process)
        self.assertLess(took, LIMIT)
        self.assertFalse(runs(child))


# The first read of the clock is the start of the wall time, the second the start of
# the count, so the third is the first step that counts toward the cap.
FIRST_STEP = 3
FREEZE_LINE = "jig run-check: the host did not run for 31 s"


class FreezeTest(TempTestCase):
    """The cap counts only the time in which the host ran, read by a fixture clock."""

    def setUp(self):
        super().setUp()
        self.module = load_run_check()
        # Fast reads, so that a cap of 10 fixture seconds takes well under a second.
        self.module.TICK_SECONDS = 0.02
        self.output = self.tmp / "out.txt"
        self.mark = self.tmp / "jumped"
        # A stop at the cap ignores SIGTERM in this process, and every child that later
        # tests start would inherit that, so the handlers are put back after each test.
        for signum in self.module.STOP_SIGNALS:
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))

    def run_command(self, command, clock, cap=10):
        """Run the command as jig run-check does; return the code, the stderr and the output."""
        self.module.clock = clock
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code, wall, freezes = self.module.run(command, self.tmp, self.output, cap)
        self.module.add_wall_line(self.output, wall, None, freezes)
        return code, stderr.getvalue(), self.output.read_text(encoding="utf-8")

    def test_a_step_of_31_s_does_not_stop_the_command_and_is_named(self):
        # Under a cap of 10 s, the first step is 31 s and every other step is 0. The
        # command ends once the jump has been read, or after the time limit of a test if
        # it never is; the jump must not end it, and the line must name it on stderr and
        # in the output, before the wall line.
        clock = SteppedClock(0.0, FIRST_STEP, 31.0, self.mark)
        command = (f"i=0; while [ ! -e {shlex.quote(str(self.mark))} ] "
                   f"&& [ $i -lt {round(LIMIT / POLL)} ]; do sleep {POLL}; i=$((i+1)); "
                   "done; echo done")
        code, stderr, output = self.run_command(command, clock)
        self.assertEqual(code, 0, output)
        self.assertIn(FREEZE_LINE, stderr)
        self.assertEqual(output.splitlines()[-3:], ["done", FREEZE_LINE, "wall: 31s"])

    def test_a_step_of_30_s_counts_toward_the_cap(self):
        # A step of exactly 30 s is a busy host, not a stop: under a cap of 10 s, it
        # ends a command that would run for the time limit of a test, with the code of a
        # time cap. The command runs that long so that a busy host cannot let it end
        # before the step is read.
        clock = SteppedClock(0.0, FIRST_STEP, 30.0)
        code, stderr, output = self.run_command(f"sleep {LIMIT}", clock)
        self.assertEqual(code, self.module.TIMED_OUT, output)
        self.assertNotIn("did not run", stderr + output)

    def test_a_command_with_no_stop_of_the_host_ends_at_its_cap(self):
        # Every step is 1 s, so the tenth step reaches the cap of 10 s and the command,
        # which would sleep for the time limit of a test, is stopped with the code of a
        # time cap. The kill starts with exactly 10 s counted, neither before the cap
        # nor after it; the fixture clock moves only at each read, so no load moves it.
        counted = []
        kill_group = self.module.kill_group

        def note_count(process, ran=None):
            counted.append(ran.seconds)
            kill_group(process, ran)

        self.module.kill_group = note_count
        began = time.monotonic()
        code, stderr, output = self.run_command(f"sleep {LIMIT}", SteppedClock(1.0))
        self.assertEqual(code, self.module.TIMED_OUT, output)
        self.assertLess(time.monotonic() - began, LIMIT)
        self.assertEqual(counted, [10.0])
        self.assertNotIn("did not run", stderr + output)


class GroupRunsProcTest(TempTestCase):
    """group_runs reads every process of the host, and one odd entry must not stop it.

    A fixture folder stands in for /proc. The test's own process group is the group, so
    that killpg finds it and the reader is asked.
    """

    def setUp(self):
        super().setUp()
        self.module = load_run_check()
        self.module.PROC = self.tmp / "proc"
        self.group = os.getpgrp()

    def entry(self, pid, data):
        folder = self.module.PROC / str(pid)
        folder.mkdir(parents=True)
        (folder / "stat").write_bytes(data)

    def test_a_process_whose_name_is_not_utf8_is_still_read(self):
        # The only live process of the group has a name of bytes that are not UTF-8,
        # and a name cut in the middle of a character: the group still runs.
        self.entry(4001, b"4001 (odd\xff\xfe name) S 1 %d %d 0" % (self.group, self.group))
        self.entry(4002, b"4002 (cut\xe2\x82) S 1 1 1 0")
        self.assertTrue(self.module.group_runs(self.group))

    def test_entries_that_cannot_be_read_are_skipped_and_the_group_has_ended(self):
        # One entry has no closing parenthesis, one has no fields after the name, and
        # one a group that is no number; the group's own process is a zombie. The
        # reader skips the three and finds no live process of the group.
        self.entry(4001, b"4001 (no end S 1 1 1 0")
        self.entry(4002, b"4002 (empty)")
        self.entry(4003, b"4003 (word) S 1 many 1 0")
        self.entry(4004, b"4004 (gone) Z 1 %d %d 0" % (self.group, self.group))
        self.assertFalse(self.module.group_runs(self.group))


class RunCheckCase(TempTestCase):
    """A -dev root with checks.tsv, its conf file, and a private tmux server for the unit."""

    def setUp(self):
        super().setUp()
        self.dev = self.tmp / "jig-dev"
        self.dev.mkdir()
        lines = ["name\tcommand\taccount\tcap_seconds"] + ["\t".join(row) for row in ROWS]
        (self.dev / "checks.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.conf = self.home / ".config" / "jig" / "jig.conf"
        self.conf.parent.mkdir(parents=True)
        self.write_conf(ACCOUNT)
        self.srv = self.tmp / "srv"
        self.reviews = self.home / "ws" / "reviews" / "jig"
        self.tmux_dir = self.tmp / "tmux"
        self.tmux_dir.mkdir()
        self.runs = 0
        self.addCleanup(self.end_tmux)

    def write_conf(self, implementer):
        self.conf.write_text(f"REPO={self.dev}\nBRANCH=master\nIMPL_ACCOUNT={implementer}\n",
                             encoding="utf-8")

    def tmux_env(self):
        return self.env(TMUX_TMPDIR=str(self.tmux_dir), JIG_SRV=str(self.srv))

    def end_tmux(self):
        run(["tmux", "kill-server"], env=self.tmux_env())

    def in_session(self, session, *args):
        """Run jig run-check inside a tmux session of that name; return code, stdout, stderr."""
        return self.finish(self.start(session, *args))

    def start(self, session, *args, umask=None):
        """Start jig run-check inside a tmux session of that name, and return at once.

        The result is the place of its output files, for finish.
        """
        self.runs += 1
        out = self.tmp / f"run{self.runs}"
        environment = " ".join(f"{key}={shlex.quote(value)}"
                               for key, value in self.tmux_env().items() if key.isidentifier())
        script = self.tmp / f"run{self.runs}.sh"
        script.write_text(
            f"#!/bin/sh\nexport {environment}\n"
            + (f"umask {umask}\n" if umask else "")
            + f"{shlex.join([str(RUN_CHECK), *args])} > {out}.out 2> {out}.err\n"
            f"echo $? > {out}.part && mv {out}.part {out}.code\n", encoding="utf-8")
        script.chmod(0o755)
        started = run(["tmux", "new-session", "-d", "-s", session, str(script)],
                      env=self.tmux_env())
        self.assertEqual(started.returncode, 0, started.stderr)
        return out

    def finish(self, out):
        """Wait for the run that start began; return its code, stdout and stderr."""
        code = pathlib.Path(f"{out}.code")
        if not wait_for(code.exists):
            self.fail(f"jig run-check did not finish: {out}")
        return (int(code.read_text(encoding="utf-8")),
                pathlib.Path(f"{out}.out").read_text(encoding="utf-8"),
                pathlib.Path(f"{out}.err").read_text(encoding="utf-8"))

    def recorded(self, name, unit="demo"):
        """Return the first line of the exit file, the exit code, with its newline."""
        return self.exit_lines(name, unit)[0] + "\n"

    def exit_lines(self, name, unit="demo"):
        return (self.reviews / f"{unit}-{name}.exit").read_text(encoding="utf-8").splitlines()

    def output(self, name, unit="demo"):
        return (self.reviews / f"{unit}-{name}.txt").read_text(encoding="utf-8")

    def assert_refused(self, result, code=1):
        """A refusal says why, and leaves no exit file and no output behind."""
        self.assertEqual(result[0], code, result)
        self.assertIn("jig run-check", result[2])
        found = sorted(path.name for path in self.reviews.glob("*")) \
            if self.reviews.exists() else []
        self.assertEqual(found, [])


class RunCheckResultTest(RunCheckCase):
    def test_a_passing_check_records_zero_and_its_output(self):
        # The row's command succeeds: the exit file holds 0 and, with no product clone
        # beside the -dev root, "-" for the product commit; the output file its text.
        result = self.in_session("jig-impl-demo", "jig", "passes")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.exit_lines("passes"), ["0", "-"])
        self.assertEqual(self.output("passes").splitlines()[0], "hello from the check")

    def test_a_failing_check_records_its_code_and_exits_with_it(self):
        result = self.in_session("jig-impl-demo", "jig", "fails")
        self.assertEqual(result[0], 3, result)
        self.assertEqual(self.recorded("fails"), "3\n")
        self.assertIn("about to fail", self.output("fails"))

    def test_a_check_past_its_cap_is_killed_with_its_children_and_records_124(self):
        # The command and the child it started both sleep past the one-second cap. A
        # busy host can only end the cap sooner, since a delay counts toward it; whether
        # the cap ends neither too early nor too late is shown on a fixture clock above.
        began = time.monotonic()
        result = self.in_session("jig-impl-demo", "jig", "slow")
        self.assertLess(time.monotonic() - began, LIMIT)
        self.assertEqual(result[0], 124, result)
        self.assertEqual(self.recorded("slow"), "124\n")
        child = int((self.dev / "child.pid").read_text(encoding="utf-8"))
        self.assertTrue(wait_for(lambda: not runs(child)), "the child still runs")

    def test_the_output_ends_with_the_wall_time_on_a_line_of_its_own(self):
        # The command's last line has no newline; the wall line still stands alone.
        result = self.in_session("jig-impl-demo", "jig", "no-newline")
        self.assertEqual(result[0], 0, result)
        lines = self.output("no-newline").splitlines()
        self.assertEqual(lines[-2], "last words")
        self.assertRegex(lines[-1], r"^wall: [0-9]+s$")
        # The command sleeps 1.2 s, so the rounded wall time is at least 1. The upper
        # bound is the most a test waits for anything: a busy host can stretch the run
        # by seconds with no fault of the tool, but a value in milliseconds or a time
        # of the clock is far above it.
        wall = int(lines[-1][len("wall: "):-1])
        self.assertGreaterEqual(wall, 1)
        self.assertLessEqual(wall, LIMIT)

    def test_the_id_comes_from_the_session_name(self):
        result = self.in_session("jig-rev-ab12", "jig", "passes")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.recorded("passes", unit="ab12"), "0\n")
        self.assertFalse((self.reviews / "demo-passes.exit").exists())

    def test_words_after_the_name_reach_the_command_quoted(self):
        # Each word arrives as one argument, with no shell expansion of its own.
        result = self.in_session("jig-impl-demo", "jig", "words", "two words", "$HOME", "a;b")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.output("words").splitlines()[:3], ["two words", "$HOME", "a;b"])

    def test_the_command_runs_in_the_root_of_the_dev_clone(self):
        self.assertEqual(self.in_session("jig-impl-demo", "jig", "where")[0], 0)
        self.assertEqual(self.output("where").splitlines()[0], str(self.dev))

    def test_a_row_names_the_product_clone_beside_the_dev_clone_as_dotdot(self):
        # The product clone is the sibling of the -dev clone, so a row that runs in the
        # root of the -dev clone reaches a product file as ../jig/<file>.
        product = self.dev.parent / "jig"
        product.mkdir()
        (product / "marker.txt").write_text("the product clone\n", encoding="utf-8")
        self.assertEqual(self.in_session("jig-impl-demo", "jig", "product")[0], 0)
        self.assertEqual(self.output("product").splitlines()[0], "the product clone")

    def test_a_new_run_replaces_the_exit_file_of_an_earlier_one(self):
        self.reviews.mkdir(parents=True)
        (self.reviews / "demo-fails.exit").write_text("0\n", encoding="utf-8")
        self.assertEqual(self.in_session("jig-impl-demo", "jig", "fails")[0], 3)
        self.assertEqual(self.recorded("fails"), "3\n")


class RunCheckRefusalTest(RunCheckCase):
    def test_refuses_outside_tmux(self):
        result = run([RUN_CHECK, "jig", "passes"], env=self.env())
        self.assert_refused((result.returncode, result.stdout, result.stderr))
        self.assertIn("not inside tmux", result.stderr)

    def test_refuses_in_a_session_of_another_project(self):
        result = self.in_session("other-impl-demo", "jig", "passes")
        self.assert_refused(result)
        self.assertIn("session of other", result[2])

    def test_refuses_in_a_session_that_is_not_a_unit(self):
        for session in ("jig-orch", "jig-impl-toolong7", "jig-boss-demo"):
            with self.subTest(session):
                self.assert_refused(self.in_session(session, "jig", "passes"))

    def test_refuses_a_row_of_another_account(self):
        result = self.in_session("jig-impl-demo", "jig", "elsewhere")
        self.assert_refused(result)
        self.assertIn("someone-else", result[2])
        self.assertFalse((self.dev / "ran.txt").exists())

    def test_refuses_an_unknown_row(self):
        result = self.in_session("jig-impl-demo", "jig", "nosuchrow")
        self.assert_refused(result)
        self.assertIn("no row nosuchrow", result[2])

    def test_a_missing_name_is_a_usage_error(self):
        result = self.in_session("jig-impl-demo", "jig")
        self.assert_refused(result, code=2)


class RunCheckCopyTest(RunCheckCase):
    """The rows run in the account of the tests, and the conf names another implementer."""

    def setUp(self):
        super().setUp()
        self.write_conf("someone-else")
        self.git_init(self.dev)
        self.git_commit_all(self.dev)
        self.head = run(["git", "-C", self.dev, "rev-parse", "HEAD"],
                        env=self.env()).stdout.strip()
        self.checks = self.srv / "checks" / "jig"
        self.checks.mkdir(parents=True)

    def copy(self, name):
        return self.checks / f"{name}.exit"

    def test_row_of_another_account_writes_the_copy_with_its_code_and_the_head(self):
        # A pass of an earlier run waits in the copy; the row now fails with 3. The copy
        # then holds 3 and the full head commit of the -dev clone, the local exit file
        # holds 3, the run exits 3, and no partial file is left in the directory.
        self.copy("fails").write_text(f"0\n{self.head}\n", encoding="utf-8")
        result = self.in_session("jig-impl-demo", "jig", "fails")
        self.assertEqual(result[0], 3, result)
        self.assertEqual(self.copy("fails").read_text(encoding="utf-8"), f"3\n{self.head}\n")
        self.assertRegex(self.head, r"^[0-9a-f]{40}$")
        self.assertEqual(self.recorded("fails"), "3\n")
        self.assertEqual(sorted(path.name for path in self.checks.iterdir()), ["fails.exit"])
        self.assertIn(str(self.copy("fails")), result[1])

    def test_row_of_the_implementer_account_writes_no_copy(self):
        # The conf names the account of the tests as the implementer: the row passes,
        # its local exit file holds 0, and the checks directory stays empty.
        self.write_conf(ACCOUNT)
        result = self.in_session("jig-impl-demo", "jig", "passes")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.recorded("passes"), "0\n")
        self.assertEqual(list(self.checks.iterdir()), [])

    def test_conf_without_an_implementer_account_means_the_implementer(self):
        # A conf file that names no IMPL_ACCOUNT stands for the account implementer, so
        # a row of the account of the tests writes a copy unless the tests run as it.
        self.conf.write_text(f"REPO={self.dev}\nBRANCH=master\n", encoding="utf-8")
        result = self.in_session("jig-impl-demo", "jig", "passes")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.copy("passes").exists(), ACCOUNT != "implementer")

    def test_copy_that_cannot_be_written_leaves_the_exit_file_and_exits_1(self):
        # The project's checks directory is missing. The row passes, so the local exit
        # file holds 0, but the run exits 1 and names the copy it could not write.
        self.checks.rmdir()
        result = self.in_session("jig-impl-demo", "jig", "passes")
        self.assertEqual(result[0], 1, result)
        self.assertEqual(self.recorded("passes"), "0\n")
        self.assertIn(f"cannot write {self.copy('passes')}", result[2])
        self.assertFalse(self.checks.exists())

    def test_clone_without_a_head_commit_writes_no_copy_and_exits_1(self):
        # The -dev root is not a git clone, so the copy cannot name the commit of the
        # run: the local exit file is written, no copy is, and the run exits 1.
        run(["rm", "-rf", self.dev / ".git"])
        result = self.in_session("jig-impl-demo", "jig", "passes")
        self.assertEqual(result[0], 1, result)
        self.assertEqual(self.recorded("passes"), "0\n")
        self.assertIn("cannot read the head commit", result[2])
        self.assertEqual(list(self.checks.iterdir()), [])


class RunCheckTwoImplementersTest(RunCheckCase):
    """The conf names two implementer accounts: another one first, then the account of the tests."""

    def setUp(self):
        super().setUp()
        self.write_conf(f"someone-else {ACCOUNT}")
        self.git_init(self.dev)
        self.git_commit_all(self.dev)
        self.checks = self.srv / "checks" / "jig"
        self.checks.mkdir(parents=True)

    def test_row_of_the_other_implementer_runs_here_and_writes_no_copy(self):
        # The row names the first implementer account; the second one runs it, records
        # its result like a row of its own, and leaves no copy for a release to read.
        result = self.in_session("jig-impl-demo", "jig", "elsewhere")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.recorded("elsewhere"), "0\n")
        self.assertTrue((self.dev / "ran.txt").exists())
        self.assertEqual(list(self.checks.iterdir()), [])

    def test_row_of_this_account_writes_no_copy_when_it_is_named_second(self):
        # The account of the tests is the second word of the key, not its whole value:
        # its own row still counts as an implementer row and leaves no copy.
        result = self.in_session("jig-impl-demo", "jig", "passes")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.recorded("passes"), "0\n")
        self.assertEqual(list(self.checks.iterdir()), [])

    def test_row_of_an_account_outside_the_implementers_is_still_refused(self):
        # Only the implementer accounts share their rows: when someone-else is not one of
        # them, its row is refused for the account, runs nothing and records nothing.
        self.write_conf(f"third {ACCOUNT}")
        result = self.in_session("jig-impl-demo", "jig", "elsewhere")
        self.assert_refused(result)
        self.assertIn("refused: account:", result[2])
        self.assertFalse((self.dev / "ran.txt").exists())
        self.assertEqual(list(self.checks.iterdir()), [])


class RunCheckTermsTest(RunCheckCase):
    """The row terms names an implementer account that is not the account of the tests."""

    def setUp(self):
        super().setUp()
        rows = [*ROWS, ("terms", "echo terms ran", "the-implementer", "60"),
                ("other", "echo should not run > ran.txt", "the-implementer", "60")]
        lines = ["name\tcommand\taccount\tcap_seconds"] + ["\t".join(row) for row in rows]
        (self.dev / "checks.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.checks = self.srv / "checks" / "jig"
        self.checks.mkdir(parents=True)

    def write_accounts(self, spec, implementer):
        self.conf.write_text(f"REPO={self.dev}\nBRANCH=master\nIMPL_ACCOUNT={implementer}\n"
                             f"SPEC_ACCOUNT={spec}\n", encoding="utf-8")

    def test_terms_runs_in_the_spec_writer_account_and_writes_no_copy(self):
        # The conf names the account of the tests as the spec writer. The row terms runs
        # there, records 0, and leaves no copy, since its own account is the implementer.
        self.write_accounts(ACCOUNT, "the-implementer")
        result = self.in_session("jig-spec-demo", "jig", "terms")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.recorded("terms"), "0\n")
        self.assertIn("terms ran", self.output("terms"))
        self.assertEqual(list(self.checks.iterdir()), [])

    def test_another_row_of_the_implementer_stays_in_its_own_account(self):
        # Only the row terms moves: a run of another implementer row in the spec writer's
        # account is refused and runs nothing.
        self.write_accounts(ACCOUNT, "the-implementer")
        result = self.in_session("jig-spec-demo", "jig", "other")
        self.assert_refused(result)
        self.assertFalse((self.dev / "ran.txt").exists())

    def test_terms_runs_in_the_second_implementer_account_and_writes_no_copy(self):
        # The conf names the account of the tests as the second of two implementer
        # accounts: the row terms runs here, records 0, and leaves no copy.
        self.write_accounts("the-spec-writer", f"the-implementer {ACCOUNT}")
        result = self.in_session("jig-impl-demo", "jig", "terms")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.recorded("terms"), "0\n")
        self.assertEqual(list(self.checks.iterdir()), [])

    def test_terms_is_refused_in_an_account_of_neither_role(self):
        # The account names come from the conf file: when it names other accounts for
        # both roles, the account of the tests may not run the row.
        self.write_accounts("the-spec-writer", "the-implementer")
        result = self.in_session("jig-spec-demo", "jig", "terms")
        self.assert_refused(result)
        self.assertIn("the-implementer", result[2])


class RunCheckHeavyCase(RunCheckCase):
    """Two fixture projects, jig and demo, with heavy rows, a host config and slots."""

    def setUp(self):
        super().setUp()
        self.heavy = self.tmp / "heavy"
        self.other = self.tmp / "demo-dev"
        self.other.mkdir()
        for root in (self.dev, self.other):
            lines = ["name\tcommand\taccount\tcap_seconds"] + \
                ["\t".join(row) for row in [*ROWS, *HEAVY_ROWS]]
            (root / "checks.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (self.conf.parent / "demo.conf").write_text(
            f"REPO={self.other}\nBRANCH=master\nIMPL_ACCOUNT={ACCOUNT}\n", encoding="utf-8")
        self.srv.mkdir()
        self.slots(1)

    def tmux_env(self):
        return self.env(TMUX_TMPDIR=str(self.tmux_dir), JIG_SRV=str(self.srv),
                        JIG_HEAVY_DIR=str(self.heavy), JIG_HEAVY_POLL=str(POLL))

    def slots(self, value):
        text = "" if value is None else f"HEAVY_SLOTS={value}\n"
        (self.srv / "host.conf").write_text(f"# host config of the test\n{text}",
                                            encoding="utf-8")

    def hold(self, text="demo\tab12\tbuild\tsomeone\t-\t1\n", number=1):
        """Hold a slot from this process, as another run would; return what lets it go."""
        self.heavy.mkdir(exist_ok=True)
        slot = jig_checks.Slot(number, jig_checks.try_slot(self.heavy / str(number)))
        self.assertIsNotNone(slot.descriptor)
        self.addCleanup(slot.release)
        os.ftruncate(slot.descriptor, 0)
        os.write(slot.descriptor, text.encode())
        return slot.release

    def release_later(self, release, seconds):
        timer = threading.Timer(seconds, release)
        timer.start()
        self.addCleanup(timer.cancel)

    def times(self, root):
        return tuple(float((root / name).read_text(encoding="utf-8"))
                     for name in ("started.txt", "ended.txt"))

    def wait_for(self, path):
        if not wait_for(lambda: path.exists() and path.read_text(encoding="utf-8").strip()):
            self.fail(f"{path} did not appear")

    def wait_until_waiting(self, out):
        """Wait until the run that start began says that it waits for a slot."""
        err = pathlib.Path(f"{out}.err")
        if not wait_for(lambda: err.exists() and WAITING in err.read_text(encoding="utf-8")):
            self.fail(f"jig run-check never said that it waits: {out}")

    def two_builds(self):
        """Start the heavy row build of both projects at once; return both results.

        The builds end only once both run, or one runs and the other says that it
        waits; a fixed run time would let a slow start on a loaded host come after
        the first build had already ended, so that nothing was left to wait for.
        """
        roots = {"jig": self.dev, "demo": self.other}
        runs = {"jig": self.start("jig-impl-one", "jig", "build"),
                "demo": self.start("demo-impl-two", "demo", "build")}
        def both_or_one_waiting():
            started = [name for name, root in roots.items()
                       if (root / "started.txt").exists()]
            waiting = [name for name, out in runs.items()
                       if pathlib.Path(f"{out}.err").exists()
                       and WAITING in pathlib.Path(f"{out}.err").read_text(encoding="utf-8")]
            return len(started) == 2 or bool(started and waiting)

        if not wait_for(both_or_one_waiting):
            self.fail("the two builds neither both ran nor had one waiting with its wait line")
        for root in roots.values():
            (root / "go").touch()
        results = {name: self.finish(out) for name, out in runs.items()}
        return results, {name: self.times(root) for name, root in roots.items()}


class RunCheckHeavyTest(RunCheckHeavyCase):
    def test_with_one_slot_two_heavy_rows_of_two_projects_run_one_after_the_other(self):
        # Both start at once and one slot is free: the one that comes second waits, says
        # whose row holds the slot and which slot it took, and starts only after the
        # first ended.
        results, times = self.two_builds()
        for project, result in results.items():
            self.assertEqual(result[0], 0, (project, result))
        first, second = sorted(times, key=lambda project: times[project][0])
        base = times[first][0]
        print(f"\none slot: {first} ran {times[first][0] - base:.2f} to "
              f"{times[first][1] - base:.2f} s, {second} ran {times[second][0] - base:.2f} to "
              f"{times[second][1] - base:.2f} s", file=sys.stderr)
        self.assertGreaterEqual(times[second][0], times[first][1])
        units = {"jig": "one", "demo": "two"}
        err = results[second][2]
        self.assertIn(f"every heavy slot is held, waiting: slot 1: project {first}, "
                      f"unit {units[first]}, row build", err)
        self.assertRegex(err, r"took heavy slot 1 after [0-9]+ s")
        self.assertNotIn("heavy slot", results[first][2])
        output = self.home / "ws" / "reviews" / second / f"{units[second]}-build.txt"
        self.assertRegex(output.read_text(encoding="utf-8").splitlines()[-2], r"^wait: [0-9]+s$")

    def test_with_two_slots_two_heavy_rows_of_two_projects_overlap(self):
        self.slots(2)
        results, times = self.two_builds()
        for project, result in results.items():
            self.assertEqual(result[0], 0, (project, result))
            self.assertNotIn("heavy slot", result[2])
        base = min(start for start, _ in times.values())
        print("\ntwo slots: " + ", ".join(
            f"{project} ran {start - base:.2f} to {end - base:.2f} s"
            for project, (start, end) in sorted(times.items())), file=sys.stderr)
        self.assertLess(times["jig"][0], times["demo"][1])
        self.assertLess(times["demo"][0], times["jig"][1])

    @unittest.skip("races with the cap on a loaded host: the second row can start after "
                   "the one-second cap has already freed the slot, so it never waits")
    def test_a_heavy_row_killed_at_its_cap_frees_its_slot_for_a_waiting_row(self):
        # The first row holds the only slot and passes its cap of one second; the row of
        # the other project waits for it, and takes the slot once the first is killed.
        capped = self.start("jig-impl-one", "jig", "capped")
        self.wait_for(self.dev / "child.pid")
        waiting = self.start("demo-impl-two", "demo", "quick")
        killed, taken = self.finish(capped), self.finish(waiting)
        self.assertEqual(killed[0], 124, killed)
        self.assertEqual(taken[0], 0, taken)
        self.assertIn("slot 1: project jig, unit one, row capped", taken[2])
        self.assertRegex(taken[2], r"took heavy slot 1 after [0-9]+ s")

    def test_a_light_row_runs_at_once_while_every_slot_is_held(self):
        # The test holds the only slot and never lets it go; a light row, by its fifth
        # field or with four fields, runs and says nothing about slots. A row that
        # waited for the slot would never finish, and its wait would fail the test at the
        # time limit of a test.
        self.hold()
        for name in ("light-row", "passes"):
            with self.subTest(name):
                result = self.in_session("jig-impl-demo", "jig", name)
                self.assertEqual(result[0], 0, result)
                self.assertNotIn("slot", result[2])

    def test_a_waiter_keeps_the_holders_text_and_names_its_holder(self):
        # The test holds the only slot with a holder line. While the row waits and polls,
        # the line stays as it was; the row's wait line names that holder. The slot is
        # let go only once the row says that it waits, so a slow start cannot find it
        # free. The quiet time after that gives the row a few polls, and fewer polls on a
        # busy host make the check weaker, never wrong.
        text = "demo\tab12\tbuild\tsomeone\t-\t1\n"
        release = self.hold(text)
        waiting = self.start("jig-impl-demo", "jig", "quick")
        self.wait_until_waiting(waiting)
        time.sleep(QUIET)
        self.assertEqual((self.heavy / "1").read_text(encoding="utf-8"), text)
        release()
        result = self.finish(waiting)
        self.assertEqual(result[0], 0, result)
        self.assertIn("slot 1: project demo, unit ab12, row build", result[2])

    def test_a_slot_with_no_usable_text_is_named_by_a_question_mark(self):
        # The test holds the only slot with an empty holder line and lets it go once
        # the row says that it waits; the wait line names the holder as a question mark.
        release = self.hold("")
        waiting = self.start("jig-impl-demo", "jig", "quick")
        self.wait_until_waiting(waiting)
        release()
        result = self.finish(waiting)
        self.assertEqual(result[0], 0, result)
        self.assertIn(f"{WAITING}: slot 1: ?", result[2])

    def test_the_cap_of_a_waiting_row_counts_only_after_its_wait(self):
        # The slot is let go a second after the row's cap would have passed, counted
        # from when the row says that it waits: it still passes, and its output names a
        # wait of at least that long before the wall time. A busy host can only make the
        # wait longer.
        release = self.hold()
        waiting = self.start("jig-impl-demo", "jig", "quick")
        self.wait_until_waiting(waiting)
        self.release_later(release, QUICK_CAP + 1)
        result = self.finish(waiting)
        self.assertEqual(result[0], 0, result)
        lines = self.output("quick").splitlines()
        self.assertEqual(lines[0], "quick ran")
        waited = re.fullmatch(r"wait: ([0-9]+)s", lines[-2])
        self.assertIsNotNone(waited, lines)
        self.assertGreaterEqual(int(waited.group(1)), QUICK_CAP + 1, lines)
        self.assertRegex(lines[-1], r"^wall: [0-9]+s$")

    def test_a_row_that_did_not_wait_has_no_wait_line(self):
        result = self.in_session("jig-impl-demo", "jig", "quick")
        self.assertEqual(result[0], 0, result)
        self.assertEqual([line for line in self.output("quick").splitlines()
                          if line.startswith("wait:")], [])

    def test_a_heavy_row_inside_a_heavy_row_runs_at_once(self):
        # One slot, held by the outer row; its command runs the inner heavy row through
        # jig run-check, which would wait for ever if it waited for the slot.
        result = self.in_session("jig-impl-demo", "jig", "outer")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.recorded("inner"), "0\n")
        self.assertIn("inner ran", self.output("inner"))
        self.assertNotIn("heavy slot", self.output("outer"))

    def test_sigterm_during_a_heavy_row_ends_its_group_and_frees_the_slot(self):
        # jig run-check gets SIGTERM while the command and its child sleep: it kills
        # their group, exits 143, and the slot is free at once for the next run. A
        # stopped run has no result, so it leaves no exit file that a report could read
        # as one.
        waiting = self.start("jig-impl-demo", "jig", "stoppable")
        self.wait_for(self.dev / "child.pid")
        holder = (self.heavy / "1").read_text(encoding="utf-8").rstrip("\n").split("\t")
        group = int((self.dev / "sh.pid").read_text(encoding="utf-8"))
        os.kill(int(holder[5]), signal.SIGTERM)
        result = self.finish(waiting)
        self.assertEqual(result[0], 143, result)
        self.assertIn("stopped by SIGTERM", result[2])
        self.assertEqual(group_members(group), [])
        self.assertFalse((self.reviews / "demo-stoppable.exit").exists())
        descriptor = jig_checks.try_slot(self.heavy / "1")
        self.assertIsNotNone(descriptor)
        os.close(descriptor)

    def test_sigterm_during_a_light_row_ends_its_group_and_writes_no_exit_file(self):
        # A light row takes no slot, but a signal still must not leave its command
        # running on into its output file: jig run-check kills the group, exits 143 and
        # writes no exit file.
        running = self.start("jig-impl-demo", "jig", "light-stoppable")
        self.wait_for(self.dev / "child.pid")
        group = int((self.dev / "sh.pid").read_text(encoding="utf-8"))
        os.kill(int((self.dev / "runner.pid").read_text(encoding="utf-8")), signal.SIGTERM)
        result = self.finish(running)
        self.assertEqual(result[0], 143, result)
        self.assertEqual(group_members(group), [])
        self.assertIn("stopped by SIGTERM", result[2])
        self.assertFalse((self.reviews / "demo-light-stoppable.exit").exists())

    def test_the_slot_directory_and_file_are_made_for_every_account(self):
        # Under a umask that keeps files private, the missing directory gets mode 2775
        # and the slot file 664, and the file holds this run's holder line.
        result = self.finish(self.start("jig-impl-demo", "jig", "quick", umask="077"))
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.heavy.stat().st_mode & 0o7777, 0o2775)
        self.assertEqual((self.heavy / "1").stat().st_mode & 0o7777, 0o664)
        fields = (self.heavy / "1").read_text(encoding="utf-8").rstrip("\n").split("\t")
        self.assertEqual(fields[:4], ["jig", "demo", "quick", ACCOUNT])
        self.assertRegex(fields[5], r"^[0-9]+$")


class RunCheckSlotsTest(RunCheckHeavyCase):
    """The number of slots that host.conf gives."""

    def test_with_no_key_a_heavy_row_runs_at_once_and_says_nothing_of_slots(self):
        # The test holds slot 1; with no limit, the row does not look at it.
        self.hold()
        for text in ("# no key\n", None):
            with self.subTest(text):
                if text is None:
                    (self.srv / "host.conf").unlink()
                else:
                    (self.srv / "host.conf").write_text(text, encoding="utf-8")
                result = self.in_session("jig-impl-demo", "jig", "quick")
                self.assertEqual(result[0], 0, result)
                self.assertNotIn("slot", result[2])

    def test_with_two_slots_and_one_held_a_heavy_row_takes_the_second(self):
        self.slots(2)
        self.hold()
        result = self.in_session("jig-impl-demo", "jig", "quick")
        self.assertEqual(result[0], 0, result)
        self.assertNotIn("slot", result[2])
        fields = (self.heavy / "2").read_text(encoding="utf-8").split("\t")
        self.assertEqual(fields[:3], ["jig", "demo", "quick"])

    def test_a_bad_number_of_slots_refuses_a_heavy_row_and_not_a_light_one(self):
        for value in ("0", "two"):
            with self.subTest(value):
                self.slots(value)
                result = self.in_session("jig-impl-demo", "jig", "quick")
                self.assert_refused(result)
                self.assertIn(f"{self.srv / 'host.conf'}: HEAVY_SLOTS='{value}'", result[2])
                light = self.in_session("jig-impl-demo", "jig", "light-row")
                self.assertEqual(light[0], 0, light)
                (self.reviews / "demo-light-row.exit").unlink()
                (self.reviews / "demo-light-row.txt").unlink()

    @unittest.skipIf(os.geteuid() == 0, "root reads a file of any mode")
    def test_an_unreadable_host_conf_refuses_a_heavy_row_and_not_a_light_one(self):
        # host.conf exists but this account cannot read it: a heavy row cannot know
        # the host's limit, so it refuses and names the file; a light row never reads
        # the file and runs.
        path = self.srv / "host.conf"
        path.chmod(0)
        result = self.in_session("jig-impl-demo", "jig", "quick")
        self.assert_refused(result)
        self.assertIn(f"cannot read {path}", result[2])
        light = self.in_session("jig-impl-demo", "jig", "light-row")
        self.assertEqual(light[0], 0, light)
        self.assertEqual(self.recorded("light-row"), "0\n")

    def test_a_weight_other_than_heavy_or_light_and_a_sixth_field_are_refused(self):
        for name in ("big", "six"):
            with self.subTest(name):
                result = self.in_session("jig-impl-demo", "jig", name)
                self.assert_refused(result)
                self.assertIn(f"the row {name} of", result[2])
                self.assertIn("heavy or light", result[2])
                self.assertFalse((self.dev / "ran.txt").exists())


# A heavy row that leaves a marker file in the root of the -dev clone, so a test can
# tell a run from a skip.
MARKED = ("marked", "touch marker.txt; echo marked", ACCOUNT, "60", "heavy")


class RunCheckSkipTest(RunCheckHeavyCase):
    """A product clone beside the -dev root, at the head of its own fixture origin."""

    def setUp(self):
        super().setUp()
        with open(self.dev / "checks.tsv", "a", encoding="utf-8") as stream:
            stream.write("\t".join(MARKED) + "\n")
        self.origin = self.tmp / "jig.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "master", str(self.origin))
        self.seed = self.git_init(self.tmp / "seed")
        self.git(self.seed, "remote", "add", "origin", str(self.origin))
        (self.seed / "tool.py").write_text("print('a tool')\n", encoding="utf-8")
        self.git_commit_all(self.seed)
        self.git(self.seed, "push", "-q", "origin", "master")
        self.product = self.tmp / "jig"
        self.git(self.tmp, "clone", "-q", "-b", "master", str(self.origin), str(self.product))
        self.head = self.git(self.product, "rev-parse", "HEAD")
        self.marker = self.dev / "marker.txt"

    def git(self, where, *args):
        result = run(["git", "-C", where, *args], env=self.env())
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def passed(self, unit="demo"):
        """Run the marked row once, so that it passes at the product's head; clear the marker."""
        result = self.in_session(f"jig-impl-{unit}", "jig", "marked")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.exit_lines("marked", unit), ["0", self.head])
        self.marker.unlink()

    def skip(self, unit="ab12"):
        return self.in_session(f"jig-impl-{unit}", "jig", "marked", "--skip-passed")

    def assert_ran(self, result, unit="ab12"):
        """The row ran: its command left the marker, and stderr says why it was not skipped."""
        self.assertEqual(result[0], 0, result)
        self.assertTrue(self.marker.exists(), result)
        self.assertNotIn("skipped", result[1])
        self.assertIn("jig run-check: runs marked: ", result[2])
        self.assertEqual(len(self.exit_lines("marked", unit)), 2)

    def test_a_run_records_the_product_commit_or_a_dash_for_a_change_or_words(self):
        # A run on the clean clone records its HEAD; a run with an untracked file in the
        # clone, and a run narrowed by words, each record "-", since neither checked
        # that commit as it stands.
        self.assertEqual(self.in_session("jig-impl-demo", "jig", "passes")[0], 0)
        self.assertEqual(self.exit_lines("passes"), ["0", self.head])
        self.assertRegex(self.head, r"^[0-9a-f]{40}$")
        (self.product / "scratch.txt").write_text("not committed\n", encoding="utf-8")
        self.assertEqual(self.in_session("jig-impl-demo", "jig", "passes")[0], 0)
        self.assertEqual(self.exit_lines("passes"), ["0", "-"])
        (self.product / "scratch.txt").unlink()
        self.assertEqual(self.in_session("jig-impl-demo", "jig", "words", "one")[0], 0)
        self.assertEqual(self.exit_lines("words"), ["0", "-"])

    def test_a_pass_at_the_origin_head_is_skipped_with_no_slot_and_no_command(self):
        # The row passed at the head that origin still has. With the only heavy slot
        # held elsewhere, the skip neither waits nor runs the command; it prints its line,
        # exits 0 and writes the three lines. A second skip stands on the first.
        self.passed()
        self.hold()
        for unit in ("ab12", "cd34"):
            with self.subTest(unit=unit):
                result = self.skip(unit)
                self.assertEqual(result, (0, f"skipped: passed at {self.head}\n", ""))
                self.assertFalse(self.marker.exists())
                self.assertEqual(self.exit_lines("marked", unit), ["0", self.head, "skipped"])
                self.assertEqual(self.output("marked", unit),
                                 f"skipped: passed at {self.head}\nwall: 0s\n")

    def test_a_skip_of_the_same_id_reads_its_own_exit_file_first(self):
        # The pass of this very ID is the last run; it is read before the run removes it.
        self.passed(unit="ab12")
        result = self.skip("ab12")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.exit_lines("marked", "ab12"), ["0", self.head, "skipped"])

    def test_a_new_commit_on_origin_makes_the_row_run(self):
        self.passed()
        (self.seed / "tool.py").write_text("print('a new tool')\n", encoding="utf-8")
        self.git_commit_all(self.seed)
        self.git(self.seed, "push", "-q", "origin", "master")
        self.assert_ran(self.skip())

    def test_a_last_run_that_failed_or_named_no_commit_makes_the_row_run(self):
        # A newer exit file of another ID is the last run of the row: one that exited 1
        # at the head, and one that passed with "-".
        self.passed()
        newer = time.time() + 5
        for text in (f"1\n{self.head}\n", "0\n-\n"):
            with self.subTest(text=text):
                fixture = self.reviews / "zz99-marked.exit"
                fixture.write_text(text, encoding="utf-8")
                os.utime(fixture, (newer, newer))
                self.assert_ran(self.skip())
                self.marker.unlink()

    def test_a_change_in_the_product_clone_makes_the_row_run(self):
        self.passed()
        (self.product / "tool.py").write_text("print('changed')\n", encoding="utf-8")
        result = self.skip()
        self.assert_ran(result)
        self.assertEqual(self.exit_lines("marked", "ab12"), ["0", "-"])

    def test_a_fetch_that_fails_makes_the_row_run(self):
        self.passed()
        self.git(self.product, "remote", "set-url", "origin", str(self.tmp / "gone.git"))
        result = self.skip()
        self.assert_ran(result)
        self.assertIn("the fetch of origin master", result[2])

    def test_skip_passed_with_a_word_after_it_is_a_usage_error(self):
        self.passed()
        result = self.in_session("jig-impl-ab12", "jig", "marked", "--skip-passed", "one")
        self.assertEqual(result[0], 2, result)
        self.assertIn("--skip-passed", result[2])
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.reviews / "ab12-marked.exit").exists())

    def test_a_skip_of_a_row_of_another_account_writes_the_copy_as_a_run(self):
        # The conf names another implementer, so the row is of another account: the skip
        # leaves the copy for the release reader, with 0 and the head of the -dev clone.
        self.passed()
        self.write_conf("someone-else")
        self.git_init(self.dev)
        self.git_commit_all(self.dev)
        dev_head = self.git(self.dev, "rev-parse", "HEAD")
        copy = self.srv / "checks" / "jig" / "marked.exit"
        copy.parent.mkdir(parents=True)
        copy.write_text(f"1\n{dev_head}\n", encoding="utf-8")
        result = self.skip()
        self.assertEqual(result[0], 0, result)
        self.assertEqual(copy.read_text(encoding="utf-8"), f"0\n{dev_head}\n")
