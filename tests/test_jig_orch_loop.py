"""jig orch: the loop keeps a live session that is its own, and tells when it stops.

The loop reads the session's pane once at each poll, and only a reply of tmux that it
can read decides whether the session ended. A tmux call that fails, replies late or
gives a line that does not parse is no reading: the loop starts nothing and polls on.
When the loop stops for a reason of its own, it writes a line "loop: stopped: ..." into
the event file of the session, and jig orch stop leaves the file orch/stopped as the
record that a stop was meant.

The tests run a private tmux server and the double for claude, as the tests of
test_jig_orch.py do. Their tmux on PATH also makes the loop's read of the pane fail,
hang or give a line that does not parse while a flag file in HOME asks for it; the
test's own reads use other tmux commands, which the flags leave alone.
"""

import fcntl
import os
import re
import signal
import subprocess
import sys
import time
import unittest
import uuid
from unittest import mock

from tests import test_jig_orch as base
from tests.support import BUSY_DELAY, COMMAND_LIMIT, LIMIT, QUIET, run

ORCH, PROJECT, SESSION = base.ORCH, base.PROJECT, base.SESSION
# The loop's time limit for each tmux call: long enough that a busy host never turns a
# call that replies at once into a call with no reply, which would start a row of polls
# with no reading that the test did not set up.
TMUX_LIMIT = str(base.TMUX_LIMIT)
# The loop's activity poll, short so that the tests that wait for a state stay quick.
ACTIVITY = "1"
# The activity poll of the test of a row of polls with no reading. The row of that test
# that must stay under 3 activity polls lasts 1.6 of them plus the delays of a busy host
# at the test's look for the row, at its sleep, and at the loop's next reading; the
# poll leaves room for a delay of BUSY_DELAY at each of the three.
ROW_ACTIVITY = str(2 * BUSY_DELAY + 1)

READ_DOUBLE = '''#!/bin/bash
if [ "$1" = list-panes ]; then
    if [ -e "$HOME/tmux-read-fails" ]; then echo "lost server" >&2; exit 1; fi
    if [ -e "$HOME/tmux-read-hangs" ]; then exec sleep 30; fi
    if [ -e "$HOME/tmux-read-garbles" ]; then echo "half a line"; exit 0; fi
fi
'''


class LoopCase(base.ReportTestCase):
    def setUp(self):
        super().setUp()
        text = base.TMUX_DOUBLE.replace("#!/bin/bash\n", READ_DOUBLE, 1)
        self.script("tmux", text.replace("@TMUX@", base.shutil.which("tmux"))
                    .replace("@SOCKET@", self.socket))

    activity_poll = ACTIVITY

    def base_env(self):
        env = super().base_env()
        env.update(JIG_ORCH_TMUX_SECONDS=TMUX_LIMIT, JIG_ORCH_ACTIVITY=self.activity_poll)
        return env

    def flag(self, name):
        return self.home / f"tmux-read-{name}"

    def activity(self):
        return self.read(self.reviews / "orch" / "activity").split("\t")[0]

    def stopped_file(self):
        return self.reviews / "orch" / "stopped"

    def stop_lines(self):
        return [line for line in self.events() if line.startswith("loop: stopped:")]

    def blind_lines(self):
        return [line for line in self.events() if line.startswith("loop: no reading:")]

    def watcher_prints(self, line):
        """Say whether the session's watcher, started now, prints the line."""
        watched = subprocess.run([str(ORCH), PROJECT, "events", "--next"], env=self.base_env(),
                                 capture_output=True, text=True, timeout=COMMAND_LIMIT,
                                 check=False)
        return line in watched.stdout.splitlines()

    def loop_without_start(self):
        """Run the loop as jig orch start runs it, but without the checks of start."""
        lock = os.open(self.reviews / "orch" / "loop.lock", os.O_RDWR | os.O_CREAT, 0o644)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        child = subprocess.Popen([sys.executable, str(ORCH), PROJECT, "loop", str(lock)],
                                 env=self.base_env(), pass_fds=(lock,),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(child.wait(LIMIT), 1)
        fcntl.flock(lock, fcntl.LOCK_UN)

    def assert_one_stop_line(self, reason):
        line = f"loop: stopped: {reason}"
        self.until(lambda: self.stop_lines(), what="the stop line")
        self.assertEqual(self.stop_lines(), [line])
        self.assertIn(f"stopped: {reason}", self.log())
        self.assertTrue(self.watcher_prints(line), "the watcher did not print the stop line")


class TestNoReading(LoopCase):
    def test_failed_reads_of_a_live_pane_with_a_dialog_leave_the_loop_and_pane_alone(self):
        # The pane is live and its own, a text is typed into its box, and then it shows
        # a dialog, so the screen has no input bar. The loop's read of the pane fails,
        # then passes its time limit, then gives a line that does not parse; then the
        # record of the IDs cannot be read. At each, the loop keeps running, the pane
        # keeps its Claude Code, nothing is respawned and no exit is counted; the inbox
        # file, the report and the queue still get their lines, and the activity file
        # keeps the state of the last reading, idle, and is never down.
        self.start()
        self.tmux("send-keys", "-t", f"={SESSION}:", "-l", "half a thought")
        (self.home / "claude-dialog").write_text("", encoding="utf-8")
        self.until(lambda: "shows no input bar" in self.log(), what="the dialog line")
        self.until(lambda: self.activity() == "idle", what="the idle state")
        pid = self.pane()["pid"]
        reasons = {"fails": "exit 1: lost server", "hangs": f"no reply within {TMUX_LIMIT} s",
                   "garbles": "a line that does not parse: 'half a line'"}
        for number, (name, reason) in enumerate(reasons.items()):
            with self.subTest(name):
                self.flag(name).write_text("", encoding="utf-8")
                self.until(lambda: f"no reading: list-panes: {reason}" in self.log(),
                           what="the line of no reading")
                note = self.srv / "in" / PROJECT / f"note-{number}.md"
                note.write_text("hello\n", encoding="utf-8")
                self.push_log(f"u{number}", "OK: done")
                self.until(lambda: self.inbox_line(note) in self.events()
                           and f"report: u{number} OK" in self.events(),
                           what="the inbox and report lines with no reading")
                self.assertEqual(self.activity(), "idle")
                self.flag(name).unlink()
                self.until(lambda: self.log().count("reading again after") == number + 1,
                           what="the next reading")
        ids = self.reviews / "orch" / "session-ids"
        recorded = ids.read_text(encoding="utf-8")
        ids.write_text(recorded.split()[0] + "\n", encoding="utf-8")
        time.sleep(QUIET)
        ids.write_text(recorded, encoding="utf-8")
        time.sleep(QUIET)
        self.assertTrue(self.loop_runs())
        self.assertEqual(self.pane()["pid"], pid)
        self.assertFalse(self.pane()["dead"])
        self.assertEqual(len(self.calls()), 1)
        self.assertNotIn("exited", self.log())
        self.assertNotIn("down", self.read(self.reviews / "orch" / "activity"))
        self.assertEqual(self.stop_lines(), [])

    def test_row_of_three_activity_polls_with_no_reading_gives_one_line(self):
        # A row of failed reads that lasts about 2 activity polls gives no line in the
        # event file; a row that lasts 3 gives exactly one, and the loop runs on.
        self.activity_poll = ROW_ACTIVITY
        self.start()
        self.flag("fails").write_text("", encoding="utf-8")
        self.until(lambda: "no reading: list-panes" in self.log(), what="the first row")
        time.sleep(1.6 * float(ROW_ACTIVITY))
        self.flag("fails").unlink()
        self.until(lambda: "reading again after" in self.log(), what="the end of the row")
        self.assertEqual(self.blind_lines(), [])
        self.flag("fails").write_text("", encoding="utf-8")
        self.until(lambda: self.blind_lines(), what="the line of a long row")
        time.sleep(3 * float(ROW_ACTIVITY))
        self.assertEqual(self.blind_lines(), ["loop: no reading: list-panes: exit 1: lost server"])
        self.assertTrue(self.loop_runs())
        self.assertEqual(len(self.calls()), 1)

    def test_dead_pane_with_no_input_bar_is_respawned(self):
        # The screen shows a dialog when Claude Code exits: the reading of the dead
        # pane decides, and the loop respawns it as at any exit.
        self.start()
        (self.home / "claude-dialog").write_text("", encoding="utf-8")
        self.until(lambda: "shows no input bar" in self.log(), what="the dialog line")
        self.end_claude()
        self.until(lambda: len(self.calls()) == 2, what="the respawn")
        self.assertEqual(self.new_sessions(), 1)

    def test_session_killed_beside_another_session_is_made_again(self):
        # The server still runs another session, so tmux says that it cannot find the
        # session: the loop makes it anew.
        self.start()
        self.tmux("new-session", "-d", "-s", "keeper", "sleep 60")
        self.tmux("kill-session", "-t", f"={SESSION}")
        self.until(lambda: len(self.calls()) == 2, what="the new session")
        # The loop's two and the test's own session beside them.
        self.assertEqual(self.new_sessions(), 3)

    def test_dead_pane_is_not_respawned_while_the_record_of_ids_is_unreadable(self):
        # Claude Code exits while the record holds one ID only: the loop cannot tell
        # whose pane it is, so it respawns nothing and does not stop; once the record
        # holds both IDs again, the pane is respawned.
        self.start()
        ids = self.reviews / "orch" / "session-ids"
        recorded = ids.read_text(encoding="utf-8")
        ids.write_text(recorded.split()[0] + "\n", encoding="utf-8")
        self.end_claude()
        self.until(lambda: "no reading: the owner test" in self.log(), what="no reading")
        time.sleep(QUIET)
        self.assertEqual(len(self.calls()), 1)
        self.assertTrue(self.loop_runs())
        ids.write_text(recorded, encoding="utf-8")
        self.until(lambda: len(self.calls()) == 2, what="the respawn")
        self.assertNotIn("stopped:", self.log())

    def test_start_refuses_a_live_pane_with_no_loop_and_leaves_it(self):
        self.start()
        os.kill(self.loop_pid(), signal.SIGKILL)
        self.until(lambda: not self.loop_runs(), what="the end of the loop")
        before = self.pane()
        refused = self.orch("start")
        self.assertEqual(refused.returncode, 1)
        self.assertIn(f"tmux session {SESSION} exists with a live pane", refused.stderr)
        self.assertEqual(self.pane(), before)
        self.assertEqual(len(self.calls()), 1)


class TestStopLine(LoopCase):
    def test_third_quick_exit_gives_one_stop_line_and_removes_the_record(self):
        # Each Claude Code exits at once. The record of an old stop is there at the
        # start; the loop stops at its third exit with no state but down written, and
        # the record is gone with it.
        self.stopped_file().parent.mkdir(parents=True, exist_ok=True)
        self.stopped_file().write_text("2026-01-01T00:00:00+00:00\n", encoding="utf-8")
        (self.home / "claude-exit-now").write_text("", encoding="utf-8")
        self.orch("start")
        self.until(lambda: not self.loop_runs(), what="the end of the loop")
        self.assert_one_stop_line(f"session {SESSION} exited 3 times in 10 minutes, so the "
                                  f"loop does not start it again; see the tee, then jig "
                                  f"orch {PROJECT} start")
        self.assertFalse(self.stopped_file().exists())

    def test_session_that_is_not_its_own_gives_one_stop_line(self):
        self.start()
        self.respawn_as_a_person(f"sleep 0.5; true --session-id {uuid.uuid4()}")
        self.until(lambda: not self.loop_runs(), what="the end of the loop")
        self.assert_one_stop_line(
            f"tmux session {SESSION} is not the loop's own: its tmux or Claude Code session "
            f"ID differs from {self.reviews / 'orch' / 'session-ids'}; the loop starts "
            f"nothing in it and leaves it as it is")

    def test_live_pane_before_the_first_start_gives_one_stop_line(self):
        # A live pane that came up after the check of start: the loop starts nothing.
        self.start()
        os.kill(self.loop_pid(), signal.SIGKILL)
        self.until(lambda: not self.loop_runs(), what="the end of the first loop")
        before = self.pane()
        self.loop_without_start()
        self.assert_one_stop_line(f"tmux session {SESSION} has a live pane that this loop "
                                  f"did not start")
        self.assertEqual(self.pane(), before)

    def test_signal_from_another_sender_gives_one_stop_line_and_leaves_the_session(self):
        self.start()
        pid = self.pane()["pid"]
        os.kill(self.loop_pid(), signal.SIGTERM)
        self.until(lambda: not self.loop_runs(), what="the end of the loop")
        self.assert_one_stop_line("signal SIGTERM")
        self.assertEqual(self.pane()["pid"], pid)
        self.assertFalse(self.pane()["dead"])
        self.assertEqual(self.activity(), "down")

    def test_stop_writes_the_record_and_no_stop_line_also_with_no_loop(self):
        # jig orch stop leaves the record with the local time and the loop writes no
        # stop line; a stop with no loop writes the record too. The next start removes
        # the record after its first write of a state other than down. A start refused
        # because a loop runs leaves a record that is there.
        self.start()
        self.assertEqual(self.orch("stop").returncode, 0)
        stamp = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d\n"
        self.assertRegex(self.read(self.stopped_file()), f"^{stamp}$")
        self.assertEqual(self.stop_lines(), [])
        self.stopped_file().unlink()
        self.assertEqual(self.orch("stop").returncode, 0)
        self.assertTrue(self.stopped_file().exists())
        self.start()
        self.until(lambda: not self.stopped_file().exists(), what="the removal of the record")
        self.assertNotEqual(self.activity(), "down")
        self.stopped_file().write_text("2026-01-01T00:00:00+00:00\n", encoding="utf-8")
        refused = self.orch("start")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("a loop runs already", refused.stderr)
        time.sleep(2 * float(ACTIVITY))
        self.assertTrue(self.stopped_file().exists())
        self.assertEqual(self.stop_lines(), [])

    def test_start_refused_for_a_live_pane_removes_the_record(self):
        self.start()
        os.kill(self.loop_pid(), signal.SIGKILL)
        self.until(lambda: not self.loop_runs(), what="the end of the loop")
        self.stopped_file().write_text("2026-01-01T00:00:00+00:00\n", encoding="utf-8")
        self.assertEqual(self.orch("start").returncode, 1)
        self.assertFalse(self.stopped_file().exists())


class TestStopLineInProcess(base.OrchTestCase):
    """The stops whose cause a test sets up inside the loop's own process."""

    def setUp(self):
        super().setUp()
        # The loop sets its own handlers for these signals and leaves them set, and
        # make check runs every test in one process. Without the old handlers back, a
        # Ctrl-C or the SIGTERM at the time cap of a check would only set a flag on a
        # loop that has ended, and a test run that hangs later would go on.
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            previous = signal.getsignal(signum)
            if previous is not None:
                self.addCleanup(signal.signal, signum, previous)

    def loop(self, orch):
        return orch.loop(float(base.POLL), 60.0, 3600.0, 0.1, 60.0, None)

    def stop_lines(self):
        return [line for line in self.events() if line.startswith("loop: stopped:")]

    def test_error_in_the_code_gives_one_stop_line_with_its_message(self):
        with mock.patch.dict(os.environ, self.base_env(), clear=True):
            orch = base.load_orch().Orch(PROJECT)
            orch.state.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(orch, "read_pane",
                                   side_effect=RuntimeError("a reply\nin two lines")):
                self.assertEqual(self.loop(orch), 1)
        self.assertEqual(self.stop_lines(),
                         ["loop: stopped: error: RuntimeError: a reply in two lines"])
        self.assertIn("Traceback", self.log())

    def test_folder_refused_before_a_start_gives_one_stop_line(self):
        # The approved list lacks a folder that the loop would pass: no session starts,
        # one stop line names the folder, and the record of an old stop is removed.
        (self.reviews / "orch").mkdir(parents=True, exist_ok=True)
        stopped = self.reviews / "orch" / "stopped"
        stopped.write_text("2026-01-01T00:00:00+00:00\n", encoding="utf-8")
        real = base.jig_dirs.approved_list

        def without_reviews(*args, **kwargs):
            return [folder for folder in real(*args, **kwargs)
                    if folder != f"~/ws/reviews/{PROJECT}"]

        with mock.patch.dict(os.environ, self.base_env(), clear=True), \
                mock.patch.object(base.jig_dirs, "approved_list", without_reviews):
            orch = base.load_orch().Orch(PROJECT)
            self.assertEqual(self.loop(orch), 1)
        self.assertEqual(self.stop_lines(),
                         [f"loop: stopped: ~/ws/reviews/{PROJECT} is not in the approved list "
                          f"of the folders of orchestrator; no session was started"])
        self.assertEqual(self.calls(), [])
        self.assertFalse(stopped.exists())


class TestPaneLine(unittest.TestCase):
    def test_line_with_a_bad_dead_flag_or_no_tmux_id_is_no_pane(self):
        orch = base.load_orch()
        good = "$1\t0\t42\t1\t%1\t/tmp/s\tclaude --session-id x"
        self.assertFalse(orch.Pane(good).dead)
        for line in (good.replace("\t0\t", "\t\t", 1), good.replace("$1", "", 1),
                     good + "\n$1\t1\t43\t1\t%2\t/tmp/s\tsh", "half a line"):
            with self.subTest(line):
                with self.assertRaises(ValueError):
                    orch.Pane(line)
        self.assertTrue(re.fullmatch(r"\S+", orch.one_line("a\tb\nc").replace(" ", "")))


if __name__ == "__main__":
    unittest.main()
