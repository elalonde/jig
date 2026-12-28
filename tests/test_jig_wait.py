import contextlib
import datetime
import importlib.machinery
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import sys
import time
import unittest
from unittest import mock

from tests.support import (BUSY_DELAY, FIXTURE_POLL, FIXTURE_POLLS, LIMIT, NO_CLEAN_ROOM,
                           POLL, QUIET, ROOT, wait_for)
from tests.test_jig_ctx import context_file
from tests.units_support import DIALOG_SCREEN, NORMAL_SCREEN, TMUX_DOUBLE, UnitsTestCase

sys.path.insert(0, str(ROOT / "lib"))

import jig_tmux  # noqa: E402

# The line under the input bar in each permission mode, as Claude Code draws it.
MODE_BARS = (
    "  ⏵⏵ auto mode on (shift+tab to cycle)",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
    "  ⏸ plan mode on (shift+tab to cycle)",
    "  ⏵⏵ bypass permissions on (shift+tab to cycle)",
    "  ? for shortcuts",
)
RULE = "─" * 40

# The fast poll of the tests that run jig wait on the real clock. On a loaded host a
# delay of a poll by more than 3 of these polls is a freeze to jig wait, which then
# counts its quiet time and its rules of 2 minutes again. So no test on this poll waits
# for one of those to pass: such a test runs on the fixture clock of WaitStateTest.
FAST = {"JIG_WAIT_POLL": str(POLL)}

(REPORT, REFUSED, USAGE, DIALOG, TIMEOUT, ENDED, UNREACHABLE, UNPUSHED, STOPPED,
 STATE_FAULT) = 0, 1, 2, 3, 4, 6, 7, 8, 9, 10
EXIT_CODES = (REPORT, REFUSED, USAGE, DIALOG, TIMEOUT, ENDED, UNREACHABLE, UNPUSHED, STOPPED,
              STATE_FAULT)

# A screen that differs at every capture, in its letters.
CHANGING_SCREEN = """printf '● step %s\\n' "$(printf 'x%.0s' $(seq 1 "$1"))"
printf '> \\n  ⏵⏵ auto mode on (shift+tab to cycle)\\n'
"""

# The bar is missing for one capture only, as when a pasted text hides it.
PASTE_THEN_NORMAL = """if [ "$1" = 1 ]; then printf '[Pasted text #1 +40 lines]\\n'
else printf '● working %s\\n> \\n  ⏵⏵ auto mode on\\n' "$(printf 'y%.0s' $(seq 1 "$1"))"; fi
"""

# The tmux double of tests/units_support.py, which also gives the process of the pane:
# 100, the process that the ps double lists as Claude Code.
WAIT_TMUX_DOUBLE = TMUX_DOUBLE.replace(
    "    capture-pane) screen ;;", "    display-message) echo 100 ;;\n    capture-pane) screen ;;")

# Stands in for ps -e -o pid= -o ppid= -o etimes= -o comm= in a worker account: the rows
# come from processes.sh, given the count of the call, or else Claude Code alone in the
# pane. The third field is the seconds since the process started.
PS_DOUBLE = """#!/bin/bash
n=$(( $(cat "$HOME/ps-calls" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$HOME/ps-calls"
if [ -f "$HOME/processes.sh" ]; then bash "$HOME/processes.sh" "$n"
else echo "100 1 5000 claude"; fi
"""

# Claude Code in the pane, with a command that it runs in the background, which a tool
# call started 10 s ago.
WITH_CHILD = 'echo "100 1 5000 claude"; echo "200 100 10 bash"\n'


# The normal screen, and at the first look at it the state file takes a dialog line
# with the time of that look, which is after the wait began.
DIALOG_AT_FIRST_LOOK = """if [ "$1" = 1 ]; then
    printf 'dialog %s\\n' "$(date -Iseconds)" > "$HOME/ws/reviews/jig/demo-state"
fi
cat "$HOME/screen"
"""

# Claude Code with a local tool server that started with it, before the first tool
# call, and a process of that server: both live as long as the session.
SESSION_CHILD = ('echo "100 1 5000 claude"; echo "200 100 4999 node"; '
                 'echo "201 200 4999 sh"\n')


def first_polls(row):
    """Return a line of processes.sh that lists the row at the first 3 polls of a wait
    only, as a process that ends after them; on the fixture clock those polls come at 0,
    32 and 64 s."""
    return f'if [ "$1" -le 3 ]; then echo "{row}"; fi\n'


# Counts its own captures: at the first the session is not there yet, as just after jig
# start took the lock; at the second it shows the normal screen; after that it is gone.
SESSION_LATE_THEN_GONE = """c=$(( $(cat "$HOME/captures" 2>/dev/null || echo 0) + 1 ))
echo "$c" > "$HOME/captures"
if [ "$c" = 2 ]; then printf '● work\\n> \\n  ⏵⏵ auto mode on\\n'; exit 0; fi
echo "can't find session" >&2; exit 1
"""

# No session at any capture; at the fourth the report commit lands on origin.
NO_SESSION_THEN_REPORT = """c=$(( $(cat "$HOME/captures" 2>/dev/null || echo 0) + 1 ))
echo "$c" > "$HOME/captures"
if [ "$c" = 4 ]; then
    git -C {seed} commit -q --no-verify --allow-empty -m "log: demo"
    git -C {seed} push -q origin master
fi
echo "can't find session" >&2; exit 1
"""


def stamp(seconds_ago=0):
    """Return a state line's time, seconds_ago before now, as date -Iseconds writes it."""
    moment = datetime.datetime.now().astimezone() - datetime.timedelta(seconds=seconds_ago)
    return moment.isoformat(timespec="seconds")


class WaitCase(UnitsTestCase):
    """Worker homes in which each lock comes with a state file that says busy, as the
    hooks write it while a tool call runs, so that only a test of the state file sees
    another state."""

    def setUp(self):
        super().setUp()
        self.script("tmux", WAIT_TMUX_DOUBLE)
        self.script("ps", PS_DOUBLE)

    def write_lock(self, account="implementer", session="jig-impl-demo", **values):
        start = super().write_lock(account, session, **values)
        unit = session.rsplit("-", 1)[1]
        if not self.state_file(account, unit).exists():
            self.set_state(account, f"busy Bash {stamp()}", unit)
        return start

    def state_file(self, account="implementer", unit="demo"):
        return self.account(account) / "ws" / "reviews" / "jig" / f"{unit}-state"

    def set_state(self, account, text, unit="demo"):
        path = self.state_file(account, unit)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def screen_reads(self, account="implementer"):
        """Return how many times jig wait read the screen of the session: once a poll.
        A test of an end at a given poll counts these reads and not the seconds, which
        a loaded host stretches."""
        args = self.account(account) / "tmux-args"
        if not args.exists():
            return 0
        return sum(line.startswith("capture-pane")
                   for line in args.read_text(encoding="utf-8").splitlines())

    def run_wait(self, clock, **settings):
        """Run jig wait on the unit in this process with the fixture clock, with the poll
        of 30 s in use on that clock; return its exit code, or None when the clock ended
        it, with its stdout and stderr."""
        module = load_wait()
        module.time = clock
        env = self.base_env(JIG_WAIT_POLL=str(FIXTURE_POLL), **settings)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = module.main(["jig", "demo"])
            except Ended:
                code = None
        return code, out.getvalue(), err.getvalue()


class JigWaitTest(WaitCase):

    def wait(self, settings=FAST, unit="demo"):
        return self.tool("wait", "jig", unit, **settings)

    def test_wait_ends_on_the_report_commit(self):
        self.write_lock()
        self.set_screen("implementer", NORMAL_SCREEN)
        self.push_subject("status: demo start")
        self.push_subject("log: demo")
        result = self.wait(FAST)
        self.assertEqual(result.returncode, REPORT, result.stdout + result.stderr)
        self.assertIn("report commit", result.stdout)

    def test_wait_ends_on_a_report_commit_that_lands_while_it_waits(self):
        self.write_lock()
        self.push_subject("status: demo start")
        # The test pushes from inside the double, after a few polls.
        self.set_screen_script("implementer", CHANGING_SCREEN + (
            f'[ "$1" = 4 ] && git -C {self.seed} commit -q --no-verify --allow-empty '
            f'-m "log: demo" && git -C {self.seed} push -q origin master; true\n'))
        result = self.wait(FAST)
        self.assertEqual(result.returncode, REPORT, result.stdout + result.stderr)

    def test_wait_does_not_take_a_report_from_before_the_last_start(self):
        self.write_lock()
        self.set_screen_script("implementer", CHANGING_SCREEN)
        self.end_session_after("implementer", 3)
        self.push_subject("log: demo")
        self.push_subject("status: demo start")
        result = self.wait(FAST)
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)

    def clone_ref(self, ref):
        return self.ok(["git", "-C", self.clone, "rev-parse", "-q", "--verify", ref])

    def test_wait_leaves_the_remote_tracking_ref_and_fetch_head_alone(self):
        # The fetch of a wait must not write what jig start, close and report fetch into,
        # or two fetches at once make the command fail. So after a wait that ends on the
        # report, the clone's view of origin is still the one from before the report.
        before = self.clone_ref("refs/remotes/origin/master")
        self.write_lock()
        self.set_screen("implementer", NORMAL_SCREEN)
        self.push_subject("status: demo start")
        self.push_subject("log: demo")
        result = self.wait(FAST)
        self.assertEqual(result.returncode, REPORT, result.stdout + result.stderr)
        self.assertEqual(self.clone_ref("refs/remotes/origin/master"), before)
        self.assertFalse((self.clone / ".git" / "FETCH_HEAD").exists())
        self.assertEqual(self.clone_ref("refs/jig-wait/master"),
                         self.ok(["git", "-C", self.seed, "rev-parse", "HEAD"]))

    def test_an_old_report_in_the_wait_ref_does_not_end_a_wait_whose_fetch_fails(self):
        # The wait's own ref holds the report of an earlier start; the unit started again
        # since, and the clone's remote-tracking ref has that start, as jig start pushed
        # it from there. With origin gone, the wait must not take the old report: the
        # session ends with no report.
        self.push_subject("status: demo start")
        self.push_subject("log: demo")
        self.ok(["git", "-C", self.clone, "fetch", "-q", "--refmap=", "origin",
                 "+refs/heads/master:refs/jig-wait/master"])
        self.push_subject("status: demo start")
        self.ok(["git", "-C", self.clone, "fetch", "-q", "origin"])
        self.origin.rename(self.tmp / "origin-gone.git")
        self.write_lock()
        self.set_screen_script("implementer", CHANGING_SCREEN)
        self.end_session_after("implementer", 3)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)

    def test_a_report_in_the_remote_tracking_ref_ends_a_wait_whose_fetch_fails(self):
        # With origin gone, the clone's last view of origin still counts, as before:
        # the report there ends the wait.
        self.push_subject("status: demo start")
        self.push_subject("log: demo")
        self.ok(["git", "-C", self.clone, "fetch", "-q", "origin"])
        self.origin.rename(self.tmp / "origin-gone.git")
        self.write_lock()
        self.set_screen("implementer", NORMAL_SCREEN)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, REPORT, result.stdout + result.stderr)

    def test_wait_ends_on_session_end(self):
        self.write_lock()
        self.set_screen_script("implementer", CHANGING_SCREEN)
        self.end_session_after("implementer", 3)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)
        self.assertIn("ended", result.stdout)

    def test_wait_ends_on_timeout_counted_from_the_session_start(self):
        started = datetime.datetime.now().astimezone() - datetime.timedelta(minutes=4)
        self.write_lock(start=started, expected=1)
        self.set_screen_script("implementer", CHANGING_SCREEN)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, TIMEOUT, result.stdout + result.stderr)
        self.assertIn("timeout", result.stdout)

    def test_wait_does_not_time_out_before_three_times_the_expected_time(self):
        started = datetime.datetime.now().astimezone() - datetime.timedelta(minutes=2)
        self.write_lock(start=started, expected=1)
        self.set_screen_script("implementer", CHANGING_SCREEN)
        self.end_session_after("implementer", 4)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)

    def captures(self):
        return int((self.account("implementer") / "captures").read_text(encoding="utf-8"))

    def test_a_session_not_made_yet_at_a_new_lock_gives_no_end_until_it_was_live(self):
        # jig start took the lock 5 s ago and has not made the session yet: the first
        # capture finds no session, which ends nothing. The second finds it live, and
        # the third finds it gone, which now ends the wait with exit 6.
        self.write_lock(start=datetime.datetime.now().astimezone().replace(microsecond=0)
                        - datetime.timedelta(seconds=5))
        self.set_screen_script("implementer", SESSION_LATE_THEN_GONE)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)
        self.assertEqual(self.captures(), 3)

    def test_a_missing_session_at_a_lock_three_minutes_old_ends_at_once(self):
        self.write_lock(start=datetime.datetime.now().astimezone().replace(microsecond=0)
                        - datetime.timedelta(minutes=3))
        self.set_screen_script("implementer", SESSION_LATE_THEN_GONE)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)
        self.assertEqual(self.captures(), 1)

    def test_a_session_not_made_yet_does_not_count_as_an_account_out_of_reach(self):
        # Four captures find no session at a new lock; the report then lands. Neither
        # exit 6 nor exit 7 comes first.
        self.write_lock()
        self.push_subject("status: demo start")
        self.set_screen_script("implementer", NO_SESSION_THEN_REPORT.format(seed=self.seed))
        result = self.wait(FAST)
        self.assertEqual(result.returncode, REPORT, result.stdout + result.stderr)
        self.assertEqual(self.captures(), 4)

    def test_wait_reports_a_dialog_at_once(self):
        self.write_lock()
        self.set_screen("implementer", DIALOG_SCREEN)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, DIALOG, result.stdout + result.stderr)
        # At once: at the first poll at which a screen with no input bar is a dialog.
        self.assertEqual(self.screen_reads(), jig_tmux.DIALOG_POLLS,
                         result.stdout + result.stderr)
        self.assertIn("Do you want to proceed?", result.stdout)

    def test_wait_reads_the_bar_of_every_permission_mode_as_no_dialog(self):
        home = self.account("implementer")
        for bar in MODE_BARS:
            with self.subTest(bar=bar):
                (home / "tmux-calls").unlink(missing_ok=True)
                self.write_lock()
                self.set_screen("implementer", f"● Running the tests\n\n{RULE}\n>\n{RULE}\n{bar}\n")
                # Four polls in which a missing bar would have been a dialog, then the end.
                self.end_session_after("implementer", 6)
                result = self.wait(FAST)
                self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)

    def test_dialog_test_finds_each_bar_and_no_bar_on_a_dialog(self):
        for bar in MODE_BARS:
            self.assertTrue(jig_tmux.has_input_bar(f"● done\n{RULE}\n>\n{RULE}\n{bar}\n"), bar)
        self.assertFalse(jig_tmux.has_input_bar(DIALOG_SCREEN))
        self.assertFalse(jig_tmux.has_input_bar(f"● done\n{RULE}\n>\n{RULE}\n"))

    def test_wait_takes_a_bar_missing_for_one_poll_for_no_dialog(self):
        self.write_lock()
        self.set_screen_script("implementer", PASTE_THEN_NORMAL)
        self.end_session_after("implementer", 5)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)

    def test_wait_prints_no_screen_for_the_specwriter_account(self):
        self.write_lock(account="specwriter", session="jig-spec-demo")
        self.set_screen("specwriter", "REFERENCE TEXT\n" + NORMAL_SCREEN)
        # A state file that does not parse ends the wait with the screen.
        self.set_state("specwriter", "not a state line\n")
        result = self.wait()
        self.assertEqual(result.returncode, STATE_FAULT, result.stdout + result.stderr)
        self.assertNotIn("REFERENCE TEXT", result.stdout + result.stderr)
        self.assertIn("tmux attach -t jig-spec-demo", result.stdout)

    def test_wait_prints_no_dialog_screen_for_the_specwriter_account(self):
        self.write_lock(account="specwriter", session="jig-rev-demo")
        self.set_screen("specwriter", "REFERENCE TEXT\n" + DIALOG_SCREEN)
        result = self.wait(FAST)
        self.assertEqual(result.returncode, DIALOG, result.stdout + result.stderr)
        self.assertNotIn("REFERENCE TEXT", result.stdout + result.stderr)
        self.assertNotIn("proceed", result.stdout + result.stderr)
        self.assertIn("tmux attach -t jig-rev-demo", result.stdout)

    def test_wait_prints_no_screen_for_another_spec_account_of_the_conf(self):
        self.write_conf("jig", SPEC_ACCOUNT="writer2")
        self.write_lock(account="writer2", session="jig-spec-demo")
        self.set_screen("writer2", "REFERENCE TEXT\n" + NORMAL_SCREEN)
        # A state file that does not parse ends the wait with the screen.
        self.set_state("writer2", "not a state line\n")
        result = self.wait()
        self.assertEqual(result.returncode, STATE_FAULT, result.stdout + result.stderr)
        self.assertNotIn("REFERENCE TEXT", result.stdout + result.stderr)

    def test_wait_prints_no_screen_for_the_specwriter_account_with_the_clean_room_on(self):
        self.set_profile("clean room: on")
        self.write_lock(account="specwriter", session="jig-spec-demo")
        self.set_screen("specwriter", "REFERENCE TEXT\n" + NORMAL_SCREEN)
        # A state file that does not parse ends the wait with the screen.
        self.set_state("specwriter", "not a state line\n")
        result = self.wait()
        self.assertEqual(result.returncode, STATE_FAULT, result.stdout + result.stderr)
        self.assertNotIn("REFERENCE TEXT", result.stdout + result.stderr)
        self.assertIn("tmux attach -t jig-spec-demo", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_wait_prints_the_specwriter_screen_with_the_clean_room_off(self):
        self.set_profile("clean room: off")
        self.write_lock(account="specwriter", session="jig-spec-demo")
        self.set_screen("specwriter", "REFERENCE TEXT\n" + NORMAL_SCREEN)
        # A state file that does not parse ends the wait with the screen.
        self.set_state("specwriter", "not a state line\n")
        result = self.wait()
        self.assertEqual(result.returncode, STATE_FAULT, result.stdout + result.stderr)
        self.assertIn("REFERENCE TEXT", result.stdout)
        self.assertNotIn("tmux attach", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_wait_with_no_value_prints_no_specwriter_screen_and_says_so(self):
        # No kickoff tag yet, then a profile with two lines for the clean room.
        for lines in ((), ("clean room: off", "clean room: off")):
            with self.subTest(lines):
                if lines:
                    self.set_profile(*lines)
                self.write_lock(account="specwriter", session="jig-spec-demo")
                self.set_screen("specwriter", "REFERENCE TEXT\n" + NORMAL_SCREEN)
                # A state file that does not parse ends the wait with the screen.
                self.set_state("specwriter", "not a state line\n")
                result = self.wait()
                self.assertEqual(result.returncode, STATE_FAULT, result.stdout + result.stderr)
                self.assertNotIn("REFERENCE TEXT", result.stdout + result.stderr)
                self.assertIn("tmux attach -t jig-spec-demo", result.stdout)
                self.assertEqual(result.stderr.splitlines(), [NO_CLEAN_ROOM])

    def test_wait_reads_no_profile_for_a_session_in_another_account(self):
        self.write_lock()
        self.set_screen("implementer", "REFERENCE TEXT\n" + NORMAL_SCREEN)
        # A state file that does not parse ends the wait with the screen.
        self.set_state("implementer", "not a state line\n")
        result = self.wait()
        self.assertEqual(result.returncode, STATE_FAULT, result.stdout + result.stderr)
        self.assertIn("REFERENCE TEXT", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_wait_reaches_the_lock_account_by_ssh(self):
        self.write_lock()
        self.set_screen("implementer", DIALOG_SCREEN)
        self.wait(FAST)
        self.assertEqual(set(self.ssh_targets()), {"implementer@localhost"})

    def test_wait_ends_when_the_account_cannot_be_reached(self):
        self.write_lock()
        (self.fake / "ssh-fails").write_text("", encoding="utf-8")
        result = self.wait(FAST)
        self.assertEqual(result.returncode, UNREACHABLE, result.stdout + result.stderr)

    def test_wait_refuses_without_a_lock_for_the_unit(self):
        self.write_lock(session="jig-impl-other")
        result = self.wait(FAST)
        self.assertEqual(result.returncode, REFUSED, result.stdout + result.stderr)
        self.assertIn("no lock", result.stderr)

    def test_wait_without_a_lock_ends_on_a_report_already_on_origin(self):
        self.push_subject("log: demo")
        result = self.wait(FAST)
        self.assertEqual(result.returncode, REPORT, result.stdout + result.stderr)

    def test_wait_usage_names_every_exit_code(self):
        result = self.tool("wait", "jig")
        self.assertEqual(result.returncode, USAGE)
        self.assertIn("usage: jig wait <project> <ID> [--expected <minutes>]", result.stderr)
        for code in EXIT_CODES:
            self.assertRegex(result.stderr, rf"(?m)^ *{code}  ")
        self.assertNotRegex(result.stderr, r"(?m)^ *5  ")

    def test_wait_refuses_a_setting_that_is_not_a_positive_number(self):
        self.write_lock()
        result = self.tool("wait", "jig", "demo", JIG_WAIT_POLL="0")
        self.assertEqual(result.returncode, REFUSED)



class WaitStateTest(WaitCase):
    """The ends of a wait that come from the unit's state file.

    The worker account holds the two clones of the project beside each other, cloned
    from the fixture origin, for the test of a commit that is not pushed. The pane's
    process is Claude Code, and the ps double lists what each test gives it. The quiet
    time, 2 minutes in use, is the short QUIET of the tests on the real clock, except
    where a test sets a line's time against the 2 minutes themselves. Each test whose end
    needs that quiet time to pass runs on the fixture clock with its 2 minutes of polls
    of 30 s, because on the real clock a loaded host can start the quiet time again.
    """

    def setUp(self):
        super().setUp()
        self.start = int(self.write_lock().timestamp())
        self.set_screen("implementer", NORMAL_SCREEN)
        src = self.account("implementer") / "ws" / "src"
        src.mkdir(parents=True)
        self.clones = {name: src / name for name in ("jig-dev", "jig")}
        for path in self.clones.values():
            self.ok(["git", "clone", "-q", "-b", "master", self.origin, path])
        # The first tool call of this start ran a minute ago, before the start of each
        # process that a test lists as the work of a tool call.
        self.first_tool(stamp(60))

    def state(self, text):
        self.set_state("implementer", text + "\n")

    def first_tool_file(self):
        return self.state_file().with_name("demo-first-tool")

    def first_tool(self, text):
        self.first_tool_file().write_text(text + "\n", encoding="utf-8")

    def processes(self, script):
        (self.account("implementer") / "processes.sh").write_text(script, encoding="utf-8")

    def wait(self, quiet=QUIET):
        settings = dict(FAST, JIG_WAIT_QUIET=str(quiet)) if quiet else FAST
        return self.tool("wait", "jig", "demo", **settings)

    def wait_on_clock(self, polls=FIXTURE_POLLS):
        """Run the wait on a fixture clock that starts at the start of the lock, with the
        quiet time of 2 minutes in use, and return its exit code, its output and the
        clock.

        A test whose end needs an unbroken quiet time runs here and not on the real
        clock. On the real clock a busy host delays a fast poll by more than 3 polls, and
        jig wait takes that step for a freeze of the host and counts its quiet time
        again, so the end comes too late. This clock moves only when the wait sleeps, by
        the poll and the delay of a busy host, so no load moves it. The clock stops the
        wait at the given poll, long after any end that a test expects, so that a wait
        that never ends fails its test instead of running on.
        """
        clock = SteppedTime(self.start, jumps=dict.fromkeys(range(1, polls), BUSY_DELAY),
                            polls=polls)
        code, out, err = self.run_wait(clock)
        return code, out + err, clock

    def test_a_busy_line_that_stays_past_ten_minutes_gives_no_end(self):
        # A long check prints nothing and writes no new line: the wait runs on until
        # the session ends.
        self.state(f"busy Bash {stamp(1200)}")
        self.end_session_after("implementer", 12)
        result = self.wait()
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)

    def test_a_dialog_line_ends_the_wait_at_the_next_poll_with_the_screen(self):
        # The line is written at the first look at the screen, so its time is never
        # before the start of the wait, also when a slow start of jig wait crosses into
        # the next second: only a line from before the wait needs the screen to agree.
        self.set_screen_script("implementer", DIALOG_AT_FIRST_LOOK)
        self.end_session_after("implementer", 200)
        result = self.wait()
        self.assertEqual(result.returncode, DIALOG, result.stdout + result.stderr)
        self.assertLessEqual(self.screen_reads(), 2, result.stdout + result.stderr)
        self.assertIn("Running the tests", result.stdout)

    def test_a_screen_with_no_input_bar_for_two_polls_is_a_dialog_while_the_file_says_busy(self):
        self.set_screen("implementer", DIALOG_SCREEN)
        result = self.wait()
        self.assertEqual(result.returncode, DIALOG, result.stdout + result.stderr)
        self.assertIn("Do you want to proceed?", result.stdout)

    def test_a_dialog_line_from_before_the_wait_with_the_input_bar_gives_no_end(self):
        # A person answered the dialog and the tool call still runs: the line stays.
        self.state(f"dialog {stamp(600)}")
        self.end_session_after("implementer", 8)
        result = self.wait()
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)

    def test_a_dialog_line_from_before_the_wait_counts_when_the_bar_is_missing(self):
        # The bar is missing at the first poll only, which alone is no dialog.
        self.state(f"dialog {stamp(600)}")
        self.set_screen_script("implementer", PASTE_THEN_NORMAL)
        result = self.wait()
        self.assertEqual(result.returncode, DIALOG, result.stdout + result.stderr)

    def test_idle_with_no_process_left_for_the_quiet_time_ends_as_stopped(self):
        # The line is old, so only the wait's own quiet time of 2 minutes holds the end
        # back: the wait ends at the first poll a full quiet time after its start.
        self.state(f"idle {stamp(180)}")
        code, out, clock = self.wait_on_clock()
        self.assertEqual(code, STOPPED, out)
        self.assertGreaterEqual(clock.wall - self.start, 120, out)
        self.assertIn("the unit stopped with no report", out)
        self.assertIn("Running the tests", out)

    def test_a_busy_background_line_with_no_process_left_ends_only_at_the_timeout(self):
        # The unit ended its turn 3 minutes ago to wait for a helper agent, which is no
        # process below the session. With an idle line the wait would end after 2
        # minutes. It runs on to its timeout, 3 times the expected time of 1 minute.
        self.write_lock(start=datetime.datetime.fromtimestamp(self.start).astimezone(),
                        expected=1)
        self.state(f"busy background {stamp(180)}")
        code, out, clock = self.wait_on_clock()
        self.assertEqual(code, TIMEOUT, out)
        self.assertGreaterEqual(clock.wall - self.start, 180, out)

    def test_idle_under_a_wrapper_of_claude_code_ends_as_stopped(self):
        # The pane's process started Claude Code and waits for it: no process is left.
        self.state(f"idle {stamp(180)}")
        self.processes('echo "100 1 5000 sg"; echo "101 100 5000 claude"\n')
        code, out, _ = self.wait_on_clock()
        self.assertEqual(code, STOPPED, out)

    def test_idle_with_an_unpushed_commit_ends_with_its_own_code(self):
        # A commit that is not pushed in either clone gives code 8, its line, the screen.
        self.state(f"idle {stamp(180)}")
        for name in ("jig-dev", "jig"):
            with self.subTest(name):
                self.ok(["git", "-C", self.clones[name], "commit", "-q", "--no-verify",
                         "--allow-empty", "-m", "a report that is not pushed"])
                code, out, _ = self.wait_on_clock()
                self.assertEqual(code, UNPUSHED, out)
                self.assertIn("waits at its input prompt with a commit that is not pushed "
                              f"in ~/ws/src/{name} ", out)
                self.assertIn("Running the tests", out)
                self.ok(["git", "-C", self.clones[name], "reset", "-q", "--hard",
                         "origin/master"])

    def assert_held_back(self, code, out, clock):
        """Assert that a process seen only at the first 3 polls of the fixture clock held
        the end back. With no process left the wait would end at the poll at 128 s; a
        process seen at 0, 32 and 64 s moves the end to 192 s, the first poll a full quiet
        time after the last sight. A wait that ignored the process ends too early, and one
        that never ends reaches the clock's last poll; either fails here."""
        self.assertEqual(code, STOPPED, out)
        self.assertEqual(clock.wall - self.start, 192, out)

    def test_idle_with_a_process_left_under_claude_code_gives_no_end(self):
        # A check runs in the background at the first 3 polls, so a new turn comes when
        # it ends: the wait does not end while it shows, and ends only a full quiet time
        # after it is gone.
        self.state(f"idle {stamp(180)}")
        self.processes('echo "100 1 5000 claude"\n' + first_polls("200 100 10 bash"))
        self.assert_held_back(*self.wait_on_clock())

    def test_a_process_that_ended_inside_the_quiet_time_holds_the_end_back(self):
        # A background command shows at the first 3 polls, at 0, 32 and 64 s of the
        # clock, inside the wait's own quiet time of 2 minutes, and is gone after that.
        # With no process at all the wait would end at the poll at 128 s; it ends at
        # 192 s instead, the first poll a full quiet time after the last sight.
        self.state(f"idle {stamp(180)}")
        self.processes('echo "100 1 5000 claude"\n'
                       'if [ "$1" -le 3 ]; then echo "200 100 1 bash"; fi\n')
        code, out, clock = self.wait_on_clock()
        self.assertEqual(code, STOPPED, out)
        self.assertEqual(clock.wall - self.start, 192, out)

    def test_a_child_that_started_with_the_session_is_no_process_left(self):
        # A local tool server started with Claude Code, before the first tool call, and
        # runs on with a child of its own: the unit stopped, and the wait ends.
        self.state(f"idle {stamp(180)}")
        self.processes(SESSION_CHILD)
        code, out, _ = self.wait_on_clock()
        self.assertEqual(code, STOPPED, out)
        self.assertIn("the unit stopped with no report", out)

    def test_a_child_that_started_with_the_session_and_an_unpushed_commit_give_code_8(self):
        # The same tool server, and a commit that is not pushed in the product clone:
        # the wait ends with the code of an unpushed commit and names the clone.
        self.state(f"idle {stamp(180)}")
        self.processes(SESSION_CHILD)
        self.ok(["git", "-C", self.clones["jig"], "commit", "-q", "--no-verify",
                 "--allow-empty", "-m", "a report that is not pushed"])
        code, out, _ = self.wait_on_clock()
        self.assertEqual(code, UNPUSHED, out)
        self.assertIn("a commit that is not pushed in ~/ws/src/jig ", out)

    def test_a_report_only_in_the_review_directory_ends_as_stopped(self):
        # A unit that could not push left its report beside its state file and stopped,
        # with a tool server of the session still running: the end with no report.
        self.state(f"idle {stamp(180)}")
        self.processes(SESSION_CHILD)
        self.state_file().with_name("demo-report.md").write_text("OK\n", encoding="utf-8")
        code, out, _ = self.wait_on_clock()
        self.assertEqual(code, STOPPED, out)

    def test_a_child_that_started_after_the_first_tool_call_gives_no_end(self):
        # Beside the tool server of the session, which stays and does not count, a tool
        # call started a command in the background 10 s ago, after the first tool call,
        # and the command shows at the first 3 polls: a new turn comes at its end, so the
        # wait ends only a full quiet time after it is gone.
        self.state(f"idle {stamp(180)}")
        self.processes(SESSION_CHILD + first_polls("300 100 10 bash"))
        self.assert_held_back(*self.wait_on_clock())

    def test_a_child_that_started_within_a_second_of_the_first_tool_call_counts(self):
        # The two times are rounded to whole seconds, so a child 1 s older than the
        # first tool call can be a process of that call, and it holds the end back.
        # The child's start is exactly 1 s before the first tool call at every poll:
        # its age comes from the same clock reading that jig wait takes just before the
        # process list. A fixed age would put the start later at each new second, and a
        # date of its own in the process list could fall in the next second and put the
        # start 2 s before; either way the test would not hold the margin to 1 s.
        first = int(time.time()) - 100
        self.state(f"idle {stamp(180)}")
        self.first_tool(datetime.datetime.fromtimestamp(first).astimezone()
                        .isoformat(timespec="seconds"))
        real_date = shutil.which("date")
        self.script("date", f'#!/bin/bash\nnow=$({real_date} "$@")\n'
                            f'printf \'%s\\n\' "$now" > "$HOME/clock"\n'
                            f'printf \'%s\\n\' "$now"\n')
        self.processes('echo "100 1 5000 claude"; '
                       f'echo "200 100 $(( $(cat "$HOME/clock") - {first - 1} )) bash"\n')
        self.end_session_after("implementer", 30)
        result = self.wait()
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)

    def test_with_no_first_tool_file_every_child_of_claude_code_is_left_out(self):
        # No tool call ran in this start, as when the first turn ended at an API error,
        # so a child of Claude Code that still runs started with the session.
        self.state(f"idle {stamp(180)}")
        self.first_tool_file().unlink()
        self.processes(WITH_CHILD)
        code, out, _ = self.wait_on_clock()
        self.assertEqual(code, STOPPED, out)

    def test_with_no_first_tool_file_a_process_beside_claude_code_still_counts(self):
        # The pane's process is a wrapper that started Claude Code and also a command of
        # its own, which shows at the first 3 polls; that command is no child of Claude
        # Code, so it still counts and holds the end back until a quiet time after it.
        self.state(f"idle {stamp(180)}")
        self.first_tool_file().unlink()
        self.processes('echo "100 1 5000 sg"; echo "101 100 5000 claude"\n'
                       + first_polls("102 100 5000 sleep"))
        self.assert_held_back(*self.wait_on_clock())

    def test_a_first_tool_file_that_does_not_parse_counts_as_a_process_left(self):
        # A file with no time cannot tell the children apart, so none is left out and
        # the wait runs on, as at a read of the processes that fails. The tool server of
        # the session runs at every poll; with a first tool file that parses it would be
        # left out and the wait would end at 128 s. Here the wait never ends, and the
        # fixture clock stops it at its last poll.
        self.state(f"idle {stamp(180)}")
        self.processes(SESSION_CHILD)
        for text in ("", "yesterday", stamp(60)[:19]):
            with self.subTest(text):
                self.first_tool(text)
                code, out, clock = self.wait_on_clock()
                self.assertIsNone(code, out)
                self.assertEqual(clock.wall - self.start,
                                 (FIXTURE_POLLS - 1) * (FIXTURE_POLL + BUSY_DELAY), out)

    def test_a_starting_line_two_minutes_old_is_a_fault_of_the_hooks(self):
        self.state(f"starting {stamp(130)}")
        result = self.wait(quiet=None)
        self.assertEqual(result.returncode, STATE_FAULT, result.stdout + result.stderr)
        self.assertIn("hooks did not write", result.stdout)
        self.assertIn("Running the tests", result.stdout)

    def test_a_starting_line_younger_than_two_minutes_gives_no_end(self):
        self.state(f"starting {stamp(60)}")
        self.end_session_after("implementer", 6)
        result = self.wait(quiet=None)
        self.assertEqual(result.returncode, ENDED, result.stdout + result.stderr)

    def test_a_missing_state_file_is_a_fault(self):
        self.state_file().unlink()
        result = self.wait()
        self.assertEqual(result.returncode, STATE_FAULT, result.stdout + result.stderr)
        self.assertIn("no state file: ~/ws/reviews/jig/demo-state", result.stdout)

    def test_a_state_file_that_does_not_parse_is_a_fault(self):
        for text in ("", "busy", f"busy {stamp()}", f"idle Bash {stamp()}", "idle yesterday",
                     f"sleeping {stamp()}", f"idle {stamp()}\nidle {stamp()}",
                     f"idle {stamp()[:19]}", f"idle  {stamp()}"):
            with self.subTest(text):
                self.state(text)
                result = self.wait()
                self.assertEqual(result.returncode, STATE_FAULT, result.stdout + result.stderr)
                self.assertIn("the state file does not parse", result.stdout)

    def test_a_state_file_that_cannot_be_read_counts_as_an_account_out_of_reach(self):
        # A directory in the place of the file: cat fails there for every user, root too.
        self.state_file().unlink()
        self.state_file().mkdir()
        result = self.wait()
        self.assertEqual(result.returncode, UNREACHABLE, result.stdout + result.stderr)

    def test_the_report_on_origin_ends_the_wait_in_each_state(self):
        self.push_subject("status: demo start")
        self.push_subject("log: demo")
        self.processes(WITH_CHILD)
        for text in (f"busy Bash {stamp()}", f"dialog {stamp()}", f"idle {stamp(180)}",
                     f"starting {stamp(180)}", "not a state line", None):
            with self.subTest(text):
                if text is None:
                    self.state_file().unlink()
                else:
                    self.state(text)
                result = self.wait()
                self.assertEqual(result.returncode, REPORT, result.stdout + result.stderr)


class WaitExpectedTest(WaitCase):
    """jig wait --expected puts a new expected time beside the lock of a running unit."""

    def expected_file(self):
        return self.lock_dir / "jig-implementer.expected"

    def start_wait(self, *extra):
        """Start a jig wait that keeps running, and return once it has polled the screen."""
        process = subprocess.Popen(
            [ROOT / "libexec" / "jig-wait", "jig", "demo", *extra],
            env=self.base_env(**FAST), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True)
        self.addCleanup(self.stop, process)
        if not wait_for(self.ssh_targets):
            self.fail("the running jig wait never polled the screen")
        return process

    def polled_again(self, process):
        """Return once the running wait has made a whole poll after this call, or has
        ended. Each poll reads the screen first and rereads the file beside the lock
        later, so at the second read of the screen from now on, the poll of the first
        one has reread the file after this call."""
        reads = self.screen_reads() + 2
        wait_for(lambda: self.screen_reads() >= reads or process.poll() is not None)

    def stop(self, process):
        if process.poll() is None:
            process.kill()
        process.communicate()

    def ended(self, process):
        try:
            out, err = process.communicate(timeout=LIMIT)
        except subprocess.TimeoutExpired:
            self.fail("the running jig wait did not end")
        return process.returncode, out + err

    def lock_from_minutes_ago(self, minutes, expected):
        started = datetime.datetime.now().astimezone() - datetime.timedelta(minutes=minutes)
        self.write_lock(start=started, expected=expected)
        self.set_screen_script("implementer", CHANGING_SCREEN)

    def test_expected_gives_a_running_wait_a_shorter_timeout(self):
        # The session started 4 minutes ago with 5 expected, so a wait now runs on. A
        # second wait sets 1 minute: both end at once on the timeout, since 3x the new
        # value counts from the session start, not from either wait.
        self.lock_from_minutes_ago(4, 5)
        running = self.start_wait()
        result = self.tool("wait", "jig", "demo", "--expected", "1", **FAST)
        self.assertEqual(result.returncode, TIMEOUT, result.stdout + result.stderr)
        self.assertIn("expected 1 minutes", result.stdout)
        self.assertEqual(self.expected_file().read_text(encoding="utf-8"), "1\n")
        code, output = self.ended(running)
        self.assertEqual(code, TIMEOUT, output)
        self.assertIn("timeout: 3x 1 minutes", output)

    def test_expected_replaces_a_read_only_file_and_leaves_it_group_readable(self):
        # The old file belongs to the worker account and may not be writable here: the
        # new value still replaces it, readable by the group as jig start leaves it.
        self.lock_from_minutes_ago(4, 5)
        self.expected_file().chmod(0o444)
        result = self.tool("wait", "jig", "demo", "--expected", "1", **FAST)
        self.assertEqual(result.returncode, TIMEOUT, result.stdout + result.stderr)
        self.assertEqual(self.expected_file().read_text(encoding="utf-8"), "1\n")
        self.assertEqual(stat.S_IMODE(self.expected_file().stat().st_mode), 0o664)
        self.assertEqual(sorted(path.name for path in self.lock_dir.iterdir()),
                         ["jig-implementer", "jig-implementer.expected"])

    def test_a_wait_keeps_the_last_value_when_the_file_holds_none(self):
        # A running wait rereads the file at each poll. While the file is empty or holds
        # a word, it keeps the 5 minutes it had and runs on; a valid 1 then ends it.
        self.lock_from_minutes_ago(4, 5)
        running = self.start_wait()
        for text in ("", "soon\n"):
            self.expected_file().write_text(text, encoding="utf-8")
            self.polled_again(running)
            self.assertIsNone(running.poll(), f"the wait ended on {text!r}")
        self.expected_file().write_text("1\n", encoding="utf-8")
        code, output = self.ended(running)
        self.assertEqual(code, TIMEOUT, output)

    def test_expected_with_no_lock_refuses_in_one_line_and_writes_nothing(self):
        # Only another unit holds a lock, and the report of this one is on origin: a
        # wait without --expected would end with 0, but a new value has nowhere to go.
        self.write_lock(session="jig-impl-other")
        self.push_subject("log: demo")
        before = self.expected_file().read_text(encoding="utf-8")
        result = self.tool("wait", "jig", "demo", "--expected", "60", **FAST)
        self.assertEqual(result.returncode, REFUSED, result.stdout + result.stderr)
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertIn("no lock", result.stderr)
        self.assertEqual(self.expected_file().read_text(encoding="utf-8"), before)
        self.assertEqual(sorted(path.name for path in self.lock_dir.iterdir()),
                         ["jig-implementer", "jig-implementer.expected"])

    def test_expected_that_is_not_a_whole_number_above_zero_is_a_usage_error(self):
        # Zero, a word, a negative or fractional number, and a missing value are each a
        # usage error with the usage text, and the file beside the lock stays as it was.
        self.lock_from_minutes_ago(1, 45)
        for value in (["0"], ["soon"], ["-5"], ["1.5"], []):
            with self.subTest(value=value):
                result = self.tool("wait", "jig", "demo", "--expected", *value)
                self.assertEqual(result.returncode, USAGE, result.stdout + result.stderr)
                self.assertIn("usage: jig wait", result.stderr)
                self.assertEqual(self.expected_file().read_text(encoding="utf-8"), "45\n")


# Stands in for ssh as the double of tests/units_support.py does, and also notes the
# process that called it, so that a test can tell when each wait has polled. The worker
# part of jig send is the one command with a fifth word, the text as base64: the double
# writes the text to the file sent, or refuses it with the reason in send-refused, as
# the worker part does, and types nothing into any session. A send is noted only after
# its line is in the file, so a test that has seen the call also sees the line.
CONTEXT_SSH_DOUBLE = """#!/bin/bash
account=${1%@*}
echo "$1" >> "$FAKE/ssh-targets"
home=$FAKE/accounts/$account
[ -d "$home" ] || { echo "$PPID" >> "$FAKE/callers"; exit 255; }
cd "$home" || exit 255
read -ra words <<< "$2"
if [ "${words[0]} ${words[1]} ${words[2]}" = "python3 -I -" ] && [ "${#words[@]}" -ge 5 ]; then
    cat > /dev/null
    if [ -f "$home/send-refused" ]; then
        echo "$PPID" >> "$FAKE/callers"
        echo "refused: $(cat "$home/send-refused")" >&2; exit 1
    fi
    { printf '%s' "${words[4]}" | base64 -d; echo; } >> "$home/sent"
    echo "$PPID" >> "$FAKE/callers"
    exit 0
fi
echo "$PPID" >> "$FAKE/callers"
HOME=$home exec bash -c "$2"
"""

SESSION = "jig-impl-demo"
SOFT_LINE = ("jig: your context is {} tokens, at or above the soft limit of 400000: start no "
             "new step; finish the step in hand, push it, and report STOPPED if steps are "
             "left.")
HARD_LINE = ("jig: your context is {} tokens, at or above the hard limit of 430000: stop "
             "after your last complete pushed commit, with a clean tree, and report STOPPED "
             "if steps are left.")


class WaitContextTest(WaitCase):
    """jig wait sends a running unit one line at each context limit, once for each start."""

    def setUp(self):
        super().setUp()
        self.ssh = self.script("ssh-double", CONTEXT_SSH_DOUBLE)
        self.set_screen("implementer", NORMAL_SCREEN)
        self.events_file = self.home / "ws" / "reviews" / "jig" / "orch" / "events.log"
        self.events_file.parent.mkdir(parents=True)
        self.start = self.write_lock()
        self.push_subject("status: demo start")

    def readout(self, tokens):
        context_file(self.ctx_dir, SESSION, tokens, datetime.datetime.now().astimezone())

    def lines(self, path):
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def sent(self):
        return self.lines(self.fake / "accounts" / "implementer" / "sent")

    def events(self):
        return self.lines(self.events_file)

    def mark(self):
        return self.lines(self.lock_dir / "jig-implementer.ctx")

    def start_wait(self, **settings):
        process = subprocess.Popen(
            [ROOT / "libexec" / "jig-wait", "jig", "demo"], env=self.base_env(**FAST, **settings),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, process)
        return process

    def stop(self, process):
        if process.poll() is None:
            process.kill()
        process.communicate()

    def polled(self, *processes, calls=4):
        """Return once each wait has made a few ssh calls from now on.

        A poll reads the screen, the state file and then the readout, so four calls of
        one wait hold a read of the readout as it is now, and the call after it: the line
        that read decided on has been sent. The cap is long, so that only a hung wait reaches it.
        """
        callers = self.fake / "callers"
        callers.write_text("", encoding="utf-8")

        def done():
            seen = self.lines(callers)
            if all(seen.count(str(process.pid)) >= calls for process in processes):
                return True
            for process in processes:
                self.assertIsNone(process.poll(), "a jig wait ended while it should poll")
            return False

        if not wait_for(done):
            self.fail(f"a jig wait did not poll within {LIMIT} s")

    def arrived(self, condition):
        """Return once the condition holds, or at the time limit, so that the assertions
        after it can show what is there; only a wait that never acts reaches the cap."""
        wait_for(condition)

    def ends_on_the_report(self, process):
        self.push_subject("log: demo")
        try:
            out, err = process.communicate(timeout=LIMIT)
        except subprocess.TimeoutExpired:
            self.fail("jig wait did not end on the report commit")
        self.assertEqual(process.returncode, REPORT, out + err)

    def test_a_reading_under_the_soft_limit_sends_nothing(self):
        # 399999 tokens with no unit setting in the environment is one under the default
        # soft limit, so the unit gets no line.
        self.readout(399999)
        process = self.start_wait()
        self.polled(process)
        self.ends_on_the_report(process)
        self.assertEqual((self.sent(), self.events()), ([], []))

    def test_each_line_goes_once_and_a_later_wait_on_the_same_start_sends_none_again(self):
        # With the default limits, a wait at 400000 tokens sends the soft line once over
        # many polls; a second wait on the same start sends nothing at the same reading;
        # at 430000 it sends the hard line once. Each send is one event line, and the
        # sends do not end the waits.
        self.readout(400000)
        first = self.start_wait()
        self.polled(first)
        self.polled(first)
        self.stop(first)
        self.assertEqual(self.sent(), [SOFT_LINE.format(400000)])
        second = self.start_wait()
        self.polled(second)
        self.assertEqual(self.sent(), [SOFT_LINE.format(400000)])
        self.readout(430000)
        self.polled(second)
        self.polled(second)
        self.ends_on_the_report(second)
        self.assertEqual(self.sent(), [SOFT_LINE.format(400000), HARD_LINE.format(430000)])
        self.assertEqual(self.events(), [
            "ctx: demo 400000 tokens, at or above 400000: soft line sent",
            "ctx: demo 430000 tokens, at or above 430000: hard line sent"])
        self.assertEqual(self.mark(), [f"start={self.start.isoformat()}", "soft", "hard"])

    def test_a_first_reading_at_the_hard_limit_sends_only_the_hard_line(self):
        # The first reading, 430000 tokens, is at both default limits; a later reading
        # back at the soft limit sends no soft line after the hard one.
        self.readout(430000)
        process = self.start_wait()
        self.polled(process)
        self.readout(400000)
        self.polled(process)
        self.ends_on_the_report(process)
        self.assertEqual(self.sent(), [HARD_LINE.format(430000)])
        self.assertEqual(self.events(),
                         ["ctx: demo 430000 tokens, at or above 430000: hard line sent"])

    def test_a_refused_send_writes_its_not_sent_line_and_is_not_tried_again(self):
        (self.fake / "accounts" / "implementer" / "send-refused").write_text(
            "no input bar in the session\n", encoding="utf-8")
        self.readout(400000)
        process = self.start_wait()
        self.polled(process)
        self.polled(process)
        self.ends_on_the_report(process)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.events(), [
            "ctx: demo 400000 tokens, at or above 400000: soft line not sent: "
            "session: no input bar in the session"])

    def test_a_mark_of_another_start_counts_as_no_mark(self):
        # The mark of an earlier run of the unit names both lines, but the unit started
        # again with a new lock, so it gets the soft line again.
        earlier = self.start - datetime.timedelta(hours=2)
        (self.lock_dir / "jig-implementer.ctx").write_text(
            f"start={earlier.isoformat()}\nsoft\nhard\n", encoding="utf-8")
        self.readout(400000)
        process = self.start_wait()
        self.polled(process)
        self.ends_on_the_report(process)
        self.assertEqual(self.sent(), [SOFT_LINE.format(400000)])
        self.assertEqual(self.mark(), [f"start={self.start.isoformat()}", "soft"])

    def test_two_waits_at_once_on_one_start_send_each_line_once(self):
        # Two waits poll the same unit, as the wait of jig batch and one of the
        # orchestrator do. Both run before the readout reaches each limit, so both see
        # it at a poll: still only one of them sends each line.
        # Under load a wait writes its event line a while after its send, so the test
        # looks until both are there, then lets each wait poll again: a second send of
        # a line would show by then.
        self.readout(399999)
        first, second = self.start_wait(), self.start_wait()
        self.polled(first, second)
        self.readout(400000)
        self.polled(first, second)
        self.arrived(lambda: self.sent() and len(self.events()) >= 1)
        self.polled(first, second)
        self.assertEqual(self.sent(), [SOFT_LINE.format(400000)])
        self.readout(430000)
        self.polled(first, second)
        self.arrived(lambda: len(self.sent()) >= 2 and len(self.events()) >= 2)
        self.polled(first, second)
        self.assertEqual(self.sent(), [SOFT_LINE.format(400000), HARD_LINE.format(430000)])
        self.assertEqual(len(self.events()), 2, self.events())

    def test_a_limit_that_is_not_a_number_is_refused(self):
        for name in ("JIG_UNIT_CTX_SOFT", "JIG_UNIT_CTX_HARD"):
            with self.subTest(name):
                result = self.tool("wait", "jig", "demo", **{name: "200k"}, **FAST)
                self.assertEqual(result.returncode, REFUSED, result.stdout + result.stderr)
                self.assertIn(name, result.stderr)

    def test_the_limits_of_jig_ctx_do_not_reach_jig_wait(self):
        # Lower limits for jig ctx in the environment of a wait, as an orchestrator
        # account may still set them, do not reach the unit: at 399999 tokens it is
        # still under the unit limits.
        self.readout(399999)
        process = self.start_wait(JIG_CTX_SOFT="150000", JIG_CTX_HARD="180000")
        self.polled(process)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.events(), [])
        self.ends_on_the_report(process)

    def test_the_unit_limits_come_from_their_own_settings(self):
        self.readout(160000)
        process = self.start_wait(JIG_UNIT_CTX_SOFT="150000", JIG_UNIT_CTX_HARD="170000")
        self.polled(process)
        self.assertEqual(self.sent(), [SOFT_LINE.format(160000).replace("400000", "150000")])
        self.ends_on_the_report(process)

    def test_a_unit_soft_setting_below_the_default_holds(self):
        # JIG_UNIT_CTX_SOFT=200000 alone: a reading of 200000 tokens, half the default
        # soft limit, gets the soft line with 200000 as its limit.
        self.readout(200000)
        process = self.start_wait(JIG_UNIT_CTX_SOFT="200000")
        self.polled(process)
        self.ends_on_the_report(process)
        self.assertEqual(self.sent(), [SOFT_LINE.format(200000).replace("400000", "200000")])
        self.assertEqual(self.events(),
                         ["ctx: demo 200000 tokens, at or above 200000: soft line sent"])

    def test_usage_text_gives_the_default_unit_limits(self):
        # The text of jig wait names 400000 and 430000 as the unit defaults and none of
        # the lower limits of earlier releases, so that no reader of it adds a prefix of
        # settings to the watcher or to jig batch.
        text = " ".join(load_wait().__doc__.split())
        self.assertIn("JIG_UNIT_CTX_SOFT and JIG_UNIT_CTX_HARD, 400000 and 430000 tokens by "
                      "default", text)
        for old in ("200000", "230000", "150000", "180000"):
            self.assertNotIn(old, text)


class Ended(Exception):
    """Raised by the fixture clock to end a wait after the polls a test asked for."""


class SteppedTime:
    """A fixture clock for jig wait, in the place of its time module.

    Both clocks start at the given wall time. Each sleep moves them by the sleep, and the
    sleeps named in jumps move them by that many seconds more, as a freeze of the host
    does: the guest was stopped, and its clocks jumped over the stop at the resume. With
    polls, the sleep after that many polls raises Ended, so that a test can stop a wait
    that would run on.
    """

    def __init__(self, start, jumps=None, polls=None):
        self.wall = float(start)
        self.mono = 1000.0
        self.jumps = jumps or {}
        self.polls = polls
        self.sleeps = 0

    def time(self):
        return self.wall

    def monotonic(self):
        return self.mono

    def sleep(self, seconds):
        self.sleeps += 1
        if self.polls is not None and self.sleeps >= self.polls:
            raise Ended()
        step = seconds + self.jumps.get(self.sleeps, 0)
        self.wall += step
        self.mono += step


def load_wait():
    """Load a fresh copy of jig wait as a module, so that a test can give it a clock."""
    path = ROOT / "libexec" / "jig-wait"
    loader = importlib.machinery.SourceFileLoader("jig_wait_under_test", str(path))
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class WaitFreezeTest(WaitCase):
    """A freeze of the host between two polls, with a fixture clock and a fixture lock.

    jig wait runs in this process with the clock of SteppedTime, and polls every 30 s
    of that clock, so a step of more than 90 s is a freeze. The unit expects 2 minutes,
    so its timeout comes 360 s after the start of the lock, unless a freeze moves it.
    """

    def setUp(self):
        super().setUp()
        self.start = int(time.time())
        self.write_lock(start=datetime.datetime.fromtimestamp(self.start).astimezone(),
                        expected=2)
        self.set_screen("implementer", NORMAL_SCREEN)

    def freeze_file(self):
        return self.lock_dir / "jig-implementer.freeze"

    def at(self, offset):
        """The local time HH:MM of the given seconds after the start of the lock."""
        return datetime.datetime.fromtimestamp(self.start + offset).astimezone().strftime(
            "%H:%M")

    def test_a_step_of_four_polls_moves_the_timeout_by_the_step(self):
        # The second sleep jumps 600 s, so the step between the polls at 30 s and at
        # 660 s is 630 s. Without the move the wait would end at the poll after the
        # step, past the 360 s; it ends 630 s later instead, and the freeze is in the
        # file with the start of the lock and the times of the two polls.
        clock = SteppedTime(self.start, jumps={2: 600})
        code, out, err = self.run_wait(clock)
        self.assertEqual(code, TIMEOUT, out + err)
        self.assertEqual(clock.wall - self.start, 990, out)
        self.assertIn(f"jig wait: demo: the host did not run for 630 s; the timeout "
                      f"comes at {self.at(990)}", out)
        self.assertIn("plus 630 s in which the host did not run", out)
        self.assertEqual(self.freeze_file().read_text(encoding="utf-8"),
                         f"{self.start}\t{self.start + 30}\t{self.start + 660}\n")

    def test_a_step_of_three_polls_moves_nothing(self):
        # A step of exactly 90 s is a slow poll, not a freeze: no line, no file, and
        # the timeout comes at 360 s.
        clock = SteppedTime(self.start, jumps={2: 60})
        code, out, err = self.run_wait(clock)
        self.assertEqual(code, TIMEOUT, out + err)
        self.assertEqual(clock.wall - self.start, 360, out)
        self.assertNotIn("did not run", out + err)
        self.assertFalse(self.freeze_file().exists())

    def test_a_wait_that_starts_after_the_freeze_keeps_the_timeout_of_the_first(self):
        # The first wait sees a freeze of 630 s and is stopped at the poll after it. A
        # second wait that starts at 700 s, past the 360 s of the expected time, does
        # not end with the timeout at once: it reads the freeze from the file and ends
        # at its first poll at or after 990 s, the timeout of the first wait.
        code, out, _ = self.run_wait(SteppedTime(self.start, jumps={2: 600}, polls=3))
        self.assertIsNone(code, out)
        clock = SteppedTime(self.start + 700)
        code, out, err = self.run_wait(clock)
        self.assertEqual(code, TIMEOUT, out + err)
        self.assertEqual(clock.wall - self.start, 1000, out)
        self.assertNotIn("did not run for", out)

    def test_two_waits_that_see_one_freeze_move_the_timeout_by_it_once(self):
        # Two waits poll 15 s apart, and each sees the same stop of 600 s: one from 30 s
        # to 660 s, the other from 45 s to 675 s. Each adds its line, and together they
        # cover 645 s, so a third wait, which polls from 700 s, ends at its first poll
        # at or after 360 + 645 s, not after 360 + 1260 s.
        self.run_wait(SteppedTime(self.start, jumps={2: 600}, polls=3))
        self.run_wait(SteppedTime(self.start + 15, jumps={2: 600}, polls=3))
        self.assertEqual(len(self.freeze_file().read_text(encoding="utf-8").splitlines()), 2)
        clock = SteppedTime(self.start + 700)
        code, out, err = self.run_wait(clock)
        self.assertEqual(code, TIMEOUT, out + err)
        self.assertEqual(clock.wall - self.start, 1030, out)
        self.assertIn("plus 645 s", out)

    def test_a_missing_freeze_file_moves_nothing_and_says_nothing(self):
        # A unit past its timeout with no freeze file ends at the first poll, with no
        # line about the file.
        clock = SteppedTime(self.start + 400)
        code, out, err = self.run_wait(clock)
        self.assertEqual(code, TIMEOUT, out + err)
        self.assertEqual(clock.sleeps, 0)
        self.assertNotIn("freeze", out + err)

    def test_a_freeze_file_that_does_not_parse_moves_nothing_and_says_so_once(self):
        # A file with one bad line and one line of an hour of this start moves nothing:
        # the timeout comes at 360 s, and the line about the file comes once over all
        # the polls.
        self.freeze_file().write_text(
            f"a broken line\n{self.start}\t{self.start}\t{self.start + 3600}\n",
            encoding="utf-8")
        clock = SteppedTime(self.start)
        code, out, err = self.run_wait(clock)
        self.assertEqual(code, TIMEOUT, out + err)
        self.assertEqual(clock.wall - self.start, 360, out)
        self.assertEqual(err.count("jig wait: demo: the freeze file does not parse"), 1, err)

    def test_idle_with_no_process_ends_as_stopped_only_two_minutes_after_a_freeze(self):
        # The unit has been idle for 10 minutes with nothing left running, and the first
        # sleep jumps 600 s. At the poll after the freeze every clock says that more than
        # 2 minutes passed, but the wait ends with code 9 only 2 minutes of polls later.
        self.set_state("implementer", f"idle {stamp(600)}\n")
        self.write_lock(start=datetime.datetime.fromtimestamp(self.start).astimezone(),
                        expected=45)
        clock = SteppedTime(self.start, jumps={1: 600})
        code, out, err = self.run_wait(clock)
        self.assertEqual(code, STOPPED, out + err)
        self.assertEqual(clock.wall - self.start, 630 + 120, out)

    def test_a_starting_line_is_a_fault_only_two_minutes_after_a_freeze(self):
        # The hooks have not written yet when the first sleep jumps 600 s. The starting
        # line then looks 10 minutes old, but the fault comes 2 minutes of polls after
        # the freeze.
        self.set_state("implementer", f"starting {stamp()}\n")
        self.write_lock(start=datetime.datetime.fromtimestamp(self.start).astimezone(),
                        expected=45)
        clock = SteppedTime(self.start, jumps={1: 600})
        code, out, err = self.run_wait(clock)
        self.assertEqual(code, STATE_FAULT, out + err)
        self.assertIn("hooks did not write", out)
        self.assertEqual(clock.wall - self.start, 630 + 120, out)

    def test_a_session_not_made_yet_ends_the_wait_only_two_minutes_after_a_freeze(self):
        # jig start has just taken the lock and has not made the session, which no
        # capture finds, and the first sleep jumps 600 s. At the poll after the freeze
        # the lock looks 10 minutes old, but jig start may have had no time to make the
        # session, so the wait ends with code 6 only 2 minutes of polls later.
        self.write_lock(start=datetime.datetime.fromtimestamp(self.start).astimezone(),
                        expected=45)
        self.end_session_after("implementer", 0)
        clock = SteppedTime(self.start, jumps={1: 600})
        code, out, err = self.run_wait(clock)
        self.assertEqual(code, ENDED, out + err)
        self.assertIn("session jig-impl-demo ended with no report", out)
        self.assertEqual(clock.wall - self.start, 630 + 120, out)


if __name__ == "__main__":
    unittest.main()
