"""The lock of the orchestrator's clone: its line, its wait, its end and its pass-on.

Each test has a fixture home for the lock file, and the holders that it does not run
itself are fixture processes; no test takes the lock of a real account.
"""

import io
import os
import signal
import subprocess
import sys
import threading
import time
from unittest import mock

from tests.support import ROOT, TempTestCase, hold_clone_lock

sys.path.insert(0, str(ROOT / "lib"))

import jig_clone_lock  # noqa: E402

PROJECT = "jig"
CLONE = "/fixture/jig-dev"

# Takes the lock in a child of the test with the environment it gets and says what it
# found: "inherited" when it took no lock of its own, "took" when it did, and "busy"
# when its wait ran out.
CHILD = """
import sys
sys.path.insert(0, sys.argv[1])
import jig_clone_lock
lock = jig_clone_lock.CloneLock(sys.argv[2], "report", "u13", "fixture")
try:
    lock.take()
except jig_clone_lock.Busy:
    print("busy")
    sys.exit(0)
print("inherited" if lock.inherited else "took", flush=True)
lock.free()
"""


class CloneLockCase(TempTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, self.env(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = jig_clone_lock.lock_path(PROJECT)

    def lock(self, command="report", unit="u12", err=None):
        return jig_clone_lock.CloneLock(PROJECT, command, unit, CLONE, err=err)

    def child(self, **env):
        """Run CHILD with the environment of the test and env; return what it printed."""
        result = subprocess.run([sys.executable, "-I", "-c", CHILD, str(ROOT / "lib"),
                                 PROJECT], capture_output=True, text=True,
                                env={**os.environ, **env}, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()


class CloneLockTest(CloneLockCase):
    def test_a_holder_writes_its_line_and_empties_the_file_when_it_frees(self):
        # The lock file and its folder do not exist: the take makes both, writes the
        # holder line, and the free leaves the file empty.
        lock = self.lock()
        lock.take()
        self.assertEqual(self.path, self.home / ".cache" / "jig" / PROJECT / "clone.lock")
        self.assertEqual(self.path.read_text(encoding="utf-8"), f"report u12 {os.getpid()}\n")
        lock.free()
        self.assertEqual(self.path.read_text(encoding="utf-8"), "")

    def test_a_take_inside_a_take_of_the_same_lock_does_not_wait_for_itself(self):
        # Two nested takes in one process hold the lock once; it stays held until the
        # outer free, and only then can another process take it.
        os.environ[jig_clone_lock.WAIT_ENV] = "0.5"
        lock = self.lock(command="batch", unit=None)
        lock.take()
        lock.take()
        lock.free()
        self.assertEqual(self.path.read_text(encoding="utf-8"), f"batch - {os.getpid()}\n")
        self.assertEqual(self.child(), "busy")
        lock.free()
        self.assertEqual(self.child(), "took")

    def test_a_held_lock_makes_a_take_refuse_after_its_wait_and_name_the_holder(self):
        # A fixture process holds the lock for a minute; with a wait of 1 second the
        # take raises Busy with the line that names the holder and the time waited.
        holder = hold_clone_lock(self, os.environ.copy(), command="close", unit="u7")
        os.environ[jig_clone_lock.WAIT_ENV] = "1"
        began = time.monotonic()
        with self.assertRaises(jig_clone_lock.Busy) as caught:
            self.lock().take()
        self.assertGreaterEqual(time.monotonic() - began, 1)
        self.assertEqual(str(caught.exception),
                         f"the -dev clone {CLONE} is held by jig close u7 (pid {holder.pid}); "
                         f"waited 1 s")

    def test_a_waiting_take_prints_one_wait_line_and_takes_the_lock_when_it_frees(self):
        # The holder is killed with SIGKILL after 1.5 seconds; with the note after 0.5
        # seconds, the waiting take prints its wait line once and then takes the lock,
        # long before its wait of 30 seconds ends.
        holder = hold_clone_lock(self, os.environ.copy(), command="start", unit="u9")
        os.environ[jig_clone_lock.WAIT_ENV] = "30"
        timer = threading.Timer(1.5, holder.send_signal, (signal.SIGKILL,))
        timer.start()
        self.addCleanup(timer.cancel)
        err = io.StringIO()
        lock = self.lock(err=err)
        began = time.monotonic()
        with mock.patch.object(jig_clone_lock, "NOTE_AFTER_SECONDS", 0.5):
            lock.take()
        self.addCleanup(lock.free)
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(err.getvalue(),
                         f"jig report u12 (pid {os.getpid()}) waits for jig start u9 "
                         f"(pid {holder.pid}), which holds the lock of the -dev clone "
                         f"{CLONE}\n")
        self.assertEqual(self.path.read_text(encoding="utf-8"), f"report u12 {os.getpid()}\n")

    def test_a_holder_line_with_parts_missing_names_them_with_a_question_mark(self):
        self.assertEqual(jig_clone_lock.holder_words(""), ["?", "?", "?"])
        self.assertEqual(jig_clone_lock.holder_words("report u12\n"), ["report", "u12", "?"])

    def test_a_wait_that_is_not_a_positive_number_is_refused(self):
        os.environ[jig_clone_lock.WAIT_ENV] = "soon"
        with self.assertRaises(jig_clone_lock.Busy) as caught:
            self.lock().take()
        self.assertIn("JIG_CLONE_LOCK_WAIT must be a positive number of seconds, not soon",
                      str(caught.exception))
        self.assertFalse(self.path.exists())


class PassOnTest(CloneLockCase):
    """A child of the holder, with the value that the holder gives it."""

    def setUp(self):
        super().setUp()
        self.held = self.lock()
        self.held.take()
        self.addCleanup(self.held.free)

    def test_a_child_with_the_value_of_its_parent_takes_no_lock_and_frees_none(self):
        # The child takes and frees at once, and the lock stays the parent's, line
        # and all. A child that waited for its parent would end busy after 2 seconds.
        os.environ[jig_clone_lock.WAIT_ENV] = "2"
        env = self.held.child_env()
        self.assertEqual(env[jig_clone_lock.PASS_ENV], f"{PROJECT} {os.getpid()}")
        self.assertEqual(self.child(**env), "inherited")
        self.assertEqual(self.path.read_text(encoding="utf-8"), f"report u12 {os.getpid()}\n")
        os.environ[jig_clone_lock.WAIT_ENV] = "0.5"
        self.assertEqual(self.child(), "busy")

    def test_a_value_of_another_project_or_of_no_process_above_takes_the_lock_as_usual(self):
        # Each child waits for the lock of its parent like any command, so with a short
        # wait it ends busy: another project, a pid that is not above the child, pid 1,
        # and a value of the wrong form.
        os.environ[jig_clone_lock.WAIT_ENV] = "0.5"
        sleeper = subprocess.Popen(["sleep", "60"])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        for value in (f"other {os.getpid()}", f"{PROJECT} {sleeper.pid}", f"{PROJECT} 1",
                      f"{PROJECT}", f"{PROJECT} {os.getpid()} more"):
            with self.subTest(value=value):
                self.assertEqual(self.child(**{jig_clone_lock.PASS_ENV: value}), "busy")
