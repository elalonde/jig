"""jig orch: the supervisor loop, its event file and the watcher that reads it, the
announcements, the report lines, the delivery of jig send and the dialog report.

Each test runs a private tmux server (TMUX_TMPDIR is the test's own folder, and a tmux
first on PATH names the server) and a double for claude. The tmux on PATH notes each
send-keys call, so that a test can show that no event was typed into the session, and
keeps a copy of the event file as it was when each session was made. The tests of the
report lines add an origin repo that the project's clone was cloned from, and a second
clone that pushes the commits a unit would push. The double for claude is CLAUDE_DOUBLE
from tests/support.py, which jig send's tests share.
"""

import datetime
import fcntl
import hashlib
import json
import os
import pathlib
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest
import uuid
from unittest import mock

from tests import support
from tests.support import (BUSY_DELAY, CLAUDE_DOUBLE, COMMAND_LIMIT, LIMIT, QUIET, ROOT,
                           TempTestCase, git_ok, load_tool, push_kickoff, run, wait_for,
                           write_template_conf)
from tests.units_support import DIALOG_SCREEN

sys.path.insert(0, str(ROOT / "lib"))

import jig_dirs  # noqa: E402
import jig_tmux  # noqa: E402

ORCH = ROOT / "libexec" / "jig-orch"
LIB = ROOT / "lib"
PROJECT = "demo"
SESSION = f"{PROJECT}-orch"
# The loop polls on the scale of the tests, so that a test that waits for a line gets it
# soon; a test that sleeps a quiet time to show that a line does not come sleeps QUIET,
# several of these polls.
POLL = str(support.POLL)
# Short, so that a loop that ends spends little time on its last look for forks.
FORK_WINDOW = str(2 * support.POLL)
# The loop fetches origin once a second: often enough for a test to wait for a report
# line, and seldom enough that the fetches do not crowd the host.
REPORT_POLL = "1"
# The time limit of each tmux call of the loop in the tests of a late reply, and the time
# after which the tmux double replies to the call that it makes late. A busy host can
# delay a call that replies at once by BUSY_DELAY, which must stay inside the limit, and
# can delay the loop's own look at its limit by as much again, which must still come
# before the late reply.
TMUX_LIMIT = BUSY_DELAY + 1
LATE_REPLY = TMUX_LIMIT + 2 * BUSY_DELAY
BRANCH = "master"
STANDING = "You are the orchestrator of demo.\nRead state.md first.\n"

# A tmux that runs the real one on the test's own server. It notes each send-keys call,
# and, as a session is made, copies the event file as it is at that moment. While the
# flag file tmux-late is in HOME, the next new-session or respawn-pane is carried out
# and then gives no reply for LATE_REPLY seconds, as from a busy server; the flag is used
# up by it.
#
# While the flag file tmux-count-captures is in HOME, each capture-pane call adds a line
# to tmux-captures: the pid of the caller, "bar" when the screen shows the input bar of
# the Claude Code double and "nobar" when not, and "reported" once the supervisor log
# holds the report of a dialog and "-" before. The pid tells the loop's calls from the
# test's, and since the line is written at the call, a late look by the test cannot
# move a report to a later poll.
#
# While the flag file tmux-empty-pid is in HOME, the next display-message gets the reply
# that tmux gives right after new-session or kill-session: exit 0 and empty fields. The
# flag is used up by it.
TMUX_DOUBLE = '''#!/bin/bash
if [ "$1" = send-keys ]; then printf '%s\\n' "$*" >> "$HOME/tmux-send-keys"; fi
if [ "$1" = display-message ] && [ -e "$HOME/tmux-empty-pid" ]; then
    rm -f "$HOME/tmux-empty-pid"
    printf '\\t\\t\\t\\n'
    exit 0
fi
if [ "$1" = capture-pane ] && [ -e "$HOME/tmux-count-captures" ]; then
    screen="$HOME/tmux-screen.$$"
    @TMUX@ -L @SOCKET@ "$@" > "$screen"
    code=$?
    cat "$screen"
    shown=nobar
    if grep -q "auto mode on" "$screen"; then shown=bar; fi
    reported=-
    if grep -qs "dialog: session" "$HOME/ws/reviews/demo/orch/supervisor.log"; then
        reported=reported
    fi
    rm -f "$screen"
    printf '%s %s %s\\n' "$PPID" "$shown" "$reported" >> "$HOME/tmux-captures"
    exit "$code"
fi
if [ "$1" = new-session ]; then
    cat "$HOME/ws/reviews/demo/orch/events.log" >> "$HOME/events-at-new-session" 2>/dev/null
    echo "--" >> "$HOME/events-at-new-session"
fi
if [ -e "$HOME/tmux-late" ] && { [ "$1" = new-session ] || [ "$1" = respawn-pane ]; }; then
    rm -f "$HOME/tmux-late"
    @TMUX@ -L @SOCKET@ "$@"
    sleep @LATE@ > /dev/null 2>&1
    exit 0
fi
exec @TMUX@ -L @SOCKET@ "$@"
'''

# A git that passes every call to the real one, except the loop's fetch while a flag file
# in HOME asks it to hang or to fail.
GIT_DOUBLE = '''#!/bin/bash
if [ "$3" = fetch ]; then
    if [ -e "$HOME/fetch-stalls" ]; then exec sleep 60; fi
    if [ -e "$HOME/fetch-fails" ]; then
        echo "fatal: origin cannot be reached" >&2
        exit 128
    fi
fi
exec @GIT@ "$@"
'''


class OrchTestCase(TempTestCase):
    def setUp(self):
        super().setUp()
        self.bin_dir = self.tmp / "bin"
        self.bin_dir.mkdir()
        # A short name: the path of a Unix socket holds at most 107 bytes, and the test's
        # own folder can already be deep.
        self.socket = "orch"
        self.script("tmux", TMUX_DOUBLE.replace("@TMUX@", shutil.which("tmux"))
                    .replace("@SOCKET@", self.socket).replace("@LATE@", str(LATE_REPLY)))
        self.script("claude", CLAUDE_DOUBLE)
        self.srv = self.tmp / "srv"
        for part in ("in", "out", "blocks"):
            (self.srv / part / PROJECT).mkdir(parents=True)
        self.clone = self.home / "ws" / "src" / f"{PROJECT}-dev"
        (self.clone / "impl" / "orch").mkdir(parents=True)
        self.standing().write_text(STANDING, encoding="utf-8")
        for part in ("prompts", "reviews"):
            (self.home / "ws" / part / PROJECT).mkdir(parents=True)
        self.reviews = self.home / "ws" / "reviews" / PROJECT
        write_template_conf(self.home, PROJECT)
        self.addCleanup(self.end_all)

    def standing(self):
        return self.clone / "impl" / "orch" / "ORCHESTRATOR.md"

    def base_env(self):
        # The loop reads the lock directory for its activity file, and the account files
        # of running batches for the idle line of an account: never the host's.
        env = self.env(PATH=f"{self.bin_dir}:{os.environ['PATH']}", JIG_SRV=str(self.srv),
                       JIG_LOCK_DIR=str(self.tmp / "lock"),
                       JIG_BATCH_DIR=str(self.tmp / "batch"),
                       JIG_ORCH_POLL=getattr(self, "loop_poll", POLL),
                       JIG_ORCH_REPORT_POLL=getattr(self, "report_poll", REPORT_POLL),
                       JIG_ORCH_HOURLY=getattr(self, "hourly", "3600"),
                       JIG_ORCH_FORK_WINDOW=getattr(self, "fork_window", FORK_WINDOW))
        if hasattr(self, "tmux_seconds"):
            env["JIG_ORCH_TMUX_SECONDS"] = self.tmux_seconds
        return env

    def orch(self, *args):
        return run([ORCH, PROJECT, *args], env=self.base_env())

    def tmux(self, *args):
        return run(["tmux", *args], env=self.base_env())

    def end_all(self):
        # A loop with a long fork window would spend it all on its last look for forks
        # before it frees its lock; the cleanup ends such a loop at once, and its stop
        # then looks with the short window.
        if float(getattr(self, "fork_window", FORK_WINDOW)) > 1 and self.loop_runs():
            os.kill(self.loop_pid(), signal.SIGKILL)
            self.until(lambda: not self.loop_runs(), what="the end of the killed loop")
        run([ORCH, PROJECT, "stop"],
            env={**self.base_env(), "JIG_ORCH_FORK_WINDOW": FORK_WINDOW})
        pid = self.loop_pid()
        if pid:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        self.tmux("kill-server")

    def loop_runs(self):
        """Say whether a loop holds the lock, as jig orch tells it."""
        try:
            descriptor = os.open(self.reviews / "orch" / "loop.lock", os.O_RDWR)
        except OSError:
            return False
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(descriptor)
        return False

    def loop_pid(self):
        try:
            return int((self.reviews / "orch" / "loop.lock").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return None

    def until(self, test, seconds=LIMIT, what="the condition"):
        if not wait_for(test, seconds):
            self.fail(f"{what} did not come within {seconds} s; log:\n{self.log()}")

    def read(self, path):
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def log(self):
        return self.read(self.reviews / "orch" / "supervisor.log")

    def tee(self):
        return self.read(self.reviews / "out" / "orch.txt")

    def calls(self):
        return [json.loads(line) for line in self.read(self.home / "claude-calls.jsonl")
                .splitlines()]

    def submitted(self):
        return self.read(self.home / "claude-submitted").splitlines()

    def event_file(self):
        return self.reviews / "orch" / "events.log"

    def event_lines(self):
        """Return every line of the event file, the start lines with them."""
        return self.read(self.event_file()).splitlines()

    def events(self):
        """Return the events in the event file, without the start lines."""
        return [line for line in self.event_lines() if not line.startswith("start ")]

    def keys_sent(self):
        return self.read(self.home / "tmux-send-keys").splitlines()

    def session_ids(self):
        """Return the Claude Code session ID of each start of the double, oldest first."""
        return [call["argv"][call["argv"].index("--session-id") + 1] for call in self.calls()]

    def screen(self, session=SESSION):
        return self.tmux("capture-pane", "-p", "-t", f"={session}:").stdout

    def alive(self, session=SESSION):
        """Say whether the session exists with a live pane, as the loop tells it."""
        result = self.tmux("display-message", "-p", "-t", f"={session}:", "#{pane_dead}")
        return result.returncode == 0 and result.stdout.strip() == "0"

    def ready(self, session=SESSION):
        return "auto mode on" in self.screen(session)

    def pane(self):
        """Return the session's pane as tmux shows it, or None when the session is gone.

        Right after new-session or kill-session, tmux can exit 0 with an empty pane pid:
        the pane is not there yet, or not quite gone. Only a failed call says that the
        session is gone, so on such a reply the helper reads the pane again, up to LIMIT.
        """
        def read():
            result = self.tmux("display-message", "-p", "-t", f"={SESSION}:",
                               "#{session_id}\t#{pane_dead}\t#{pane_pid}\t"
                               "#{pane_start_command}")
            if result.returncode != 0:
                return "gone"
            fields = result.stdout.rstrip("\n").split("\t", 3)
            return fields if len(fields) == 4 and fields[2] else None

        fields = wait_for(read)
        if fields is None:
            self.fail(f"tmux showed no pane pid of {SESSION} within {LIMIT} s")
        if fields == "gone":
            return None
        tmux_id, dead, pid, command = fields
        return {"id": tmux_id, "dead": dead == "1", "pid": int(pid), "command": command}

    def loop_captures(self):
        """Return what each read of the pane by the loop showed, oldest first, as the tmux
        double notes it while tmux-count-captures is in HOME: "reported" once the report
        of a dialog is in the log, else "bar" or "nobar"."""
        reads = []
        for line in self.read(self.home / "tmux-captures").splitlines():
            pid, shown, reported = line.split()
            if int(pid) == self.loop_pid():
                reads.append("reported" if reported == "reported" else shown)
        return reads

    def recorded_ids(self):
        return self.read(self.reviews / "orch" / "session-ids")

    def new_sessions(self):
        """Count the calls of tmux new-session; a respawn in the same pane adds none."""
        return self.read(self.home / "events-at-new-session").count("--\n")

    def end_claude(self):
        """Make Claude Code in the session's pane exit, as at a rollover."""
        os.kill(self.pane()["pid"], signal.SIGTERM)
        self.until(lambda: self.pane()["dead"] or len(self.calls()) > 1,
                   what="the end of Claude Code")

    def respawn_as_a_person(self, command):
        """Run another command in the session's pane, as a person can with tmux."""
        result = self.tmux("respawn-pane", "-k", "-t", f"={SESSION}:", command)
        self.assertEqual(result.returncode, 0, result.stderr)

    def inbox_line(self, path):
        """Return the line the loop appends for the inbox file as it is now."""
        data = path.read_bytes()
        return f"inbox: {path} ({len(data)}, sha256 {hashlib.sha256(data).hexdigest()[:8]})"

    def start(self):
        result = self.orch("start")
        self.assertEqual(result.returncode, 0, result.stderr + self.log())
        self.until(self.ready, what="the session's input bar")
        return result


class TestStart(OrchTestCase):
    def test_start_refuses_without_orchestrator_md(self):
        self.standing().unlink()
        result = self.orch("start")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ORCHESTRATOR.md", result.stderr)
        self.assertFalse(self.alive())
        self.assertEqual(self.calls(), [])

    def test_start_refuses_when_a_loop_runs(self):
        self.start()
        pid = self.loop_pid()
        result = self.orch("start")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"a loop runs already, pid {pid}", result.stderr)
        self.assertEqual(len(self.calls()), 1)

    def test_start_refuses_a_session_it_did_not_start(self):
        self.tmux("new-session", "-d", "-s", SESSION, "sleep 60")
        result = self.orch("start")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"tmux session {SESSION} is not the loop's own", result.stderr)
        self.assertEqual(self.orch("stop").returncode, 0)
        self.assertTrue(self.alive(), "stop ended a session that no loop started")

    def test_start_runs_the_session_with_the_first_message_and_its_options(self):
        self.start()
        call = self.calls()[0]
        argv = call["argv"]
        self.assertEqual(call["cwd"], str(self.clone))
        self.assertEqual(argv[-1], STANDING.rstrip("\n"))
        for option, value in (("--remote-control", SESSION), ("--name", SESSION),
                              ("--model", "claude-opus-5-5"), ("--effort", "high")):
            self.assertEqual(argv[argv.index(option) + 1], value, option)
        added = [argv[index + 1] for index, word in enumerate(argv) if word == "--add-dir"]
        self.assertEqual(added, [str(self.home / "ws" / "prompts" / PROJECT), str(self.reviews),
                                 str(self.srv / "in" / PROJECT), str(self.srv / "out" / PROJECT),
                                 str(self.srv / "blocks" / PROJECT)])
        # Only the start command of the pane gives Claude Code the project's variable,
        # and start wrote jig's hooks, the end-of-turn hook among them, into the
        # account's settings.
        command = self.tmux("display-message", "-p", "-t", f"={SESSION}:",
                            "#{pane_start_command}").stdout
        self.assertIn(f"export JIG_ORCH_PROJECT={PROJECT};", command)
        account = json.loads((self.home / ".claude" / "settings.json").read_text())
        self.assertIn("jig_unit_state.py guard", json.dumps(account["hooks"]["Stop"]))
        settings = json.loads((self.clone / ".claude" / "settings.local.json").read_text())
        self.assertEqual(settings["effortLevel"], "high")
        self.assertEqual(settings["modelSettings"]["claude-opus-5-5"]["effortLevel"], "high")
        # The clone had no local settings; the mode is the one whose bar jig reads.
        self.assertEqual(settings["permissions"], {"defaultMode": "auto"})
        status = self.orch("status")
        self.assertEqual(status.returncode, 0, status.stdout)
        self.assertIn(f"session {SESSION}: pane live, its own", status.stdout)

    def test_start_keeps_the_mode_that_the_local_settings_name(self):
        # The clone's local settings already name the mode acceptEdits, a low effort and
        # a rule of their own. After the start the mode and the rule stay, and the
        # effort keys hold the supervisor's effort for its model.
        path = self.clone / ".claude" / "settings.local.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"effortLevel": "low", "permissions": {
            "defaultMode": "acceptEdits", "allow": ["Bash(ls)"]}}), encoding="utf-8")
        self.start()
        settings = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(settings["permissions"],
                         {"defaultMode": "acceptEdits", "allow": ["Bash(ls)"]})
        self.assertEqual(settings["effortLevel"], "high")
        self.assertEqual(settings["modelSettings"], {"claude-opus-5-5": {"effortLevel": "high"}})

    def test_stop_leaves_the_session_with_a_dead_pane_and_the_next_start_respawns_it(self):
        # Stop ends the loop and Claude Code, but the tmux session stays with its pane
        # dead, so that an attached client stays. The next start runs a new Claude Code
        # in that same pane, and records the same tmux ID with the new Claude Code ID.
        self.start()
        before = self.pane()
        result = self.orch("stop")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"session {SESSION} stays with its dead pane", result.stdout)
        after = self.pane()
        self.assertEqual((after["id"], after["dead"]), (before["id"], True))
        status = self.orch("status")
        self.assertEqual(status.returncode, 3, status.stdout)
        self.assertIn("loop stopped by jig orch stop", status.stdout)
        transcripts = list((self.reviews / "transcripts" / "orch").glob("*/*.jsonl"))
        self.assertEqual(len(transcripts), 1)
        self.start()
        first, second = self.session_ids()
        again = self.pane()
        self.assertEqual((again["id"], again["dead"]), (before["id"], False))
        self.assertIn(f"--session-id {second}", again["command"])
        self.assertEqual(self.recorded_ids(), f"{before['id']} {second}\n")
        self.assertEqual(self.new_sessions(), 1)


    def test_start_makes_the_directory_of_the_loop_when_it_is_missing(self):
        # The account has no review directory for the project yet. The start makes it,
        # with orch/ inside, and the event file there gets the session's start line.
        shutil.rmtree(self.reviews)
        self.start()
        self.assertTrue((self.reviews / "orch").is_dir())
        self.assertEqual(self.event_lines(), [f"start {self.session_ids()[0]}"])


class TestAnnouncements(OrchTestCase):
    def test_new_inbox_file_is_announced_within_a_minute_with_bytes_and_hash(self):
        old = self.srv / "in" / PROJECT / "old.md"
        old.write_text("there before the loop\n", encoding="utf-8")
        self.start()
        new = self.srv / "in" / PROJECT / "review.md"
        data = b"a review for the orchestrator\n" * 7
        new.write_bytes(data)
        line = f"inbox: {new} ({len(data)}, sha256 {hashlib.sha256(data).hexdigest()[:8]})"
        began = time.monotonic()
        self.until(lambda: line in self.events(), what="the inbox line")
        self.assertLess(time.monotonic() - began, 60)
        time.sleep(QUIET)
        self.assertEqual(self.events(), [line], "old.md was announced, or a line twice")

    def test_new_readback_is_announced(self):
        self.start()
        (self.srv / "out" / PROJECT / "b7k2.txt").write_text("exit 0\n", encoding="utf-8")
        self.until(lambda: "readback: b7k2" in self.events(),
                   what="the readback line")

    def test_file_that_lands_while_no_loop_runs_is_announced_at_the_next_start(self):
        self.start()
        first = self.srv / "out" / PROJECT / "b1.txt"
        first.write_text("exit 0\n", encoding="utf-8")
        self.until(lambda: "readback: b1" in self.events(),
                   what="the first readback line")
        self.assertEqual(self.orch("stop").returncode, 0, self.log())
        self.until(lambda: not self.alive(), what="the end of the session")
        (self.srv / "out" / PROJECT / "b2.txt").write_text("exit 0\n", encoding="utf-8")
        self.start()
        self.until(lambda: "readback: b2" in self.events(),
                   what="the readback that came while no loop ran")
        time.sleep(QUIET)
        lines = [line for line in self.events() if line.startswith("readback:")]
        self.assertEqual(lines, ["readback: b1", "readback: b2"])

    def test_readback_of_a_block_that_pauses_is_announced_once_when_complete(self):
        self.start()
        block = self.srv / "blocks" / PROJECT / "b9.sh"
        # The pause is twenty polls of the loop: a readback that held still for one would
        # be announced.
        block.write_text(f"echo start\nsleep {20 * float(POLL):g}\necho end\n",
                         encoding="utf-8")
        digest = hashlib.sha256(block.read_bytes()).hexdigest()[:8]
        running = subprocess.Popen([str(ROOT / "libexec" / "jig-run"), PROJECT, "b9", digest],
                                   env=self.base_env(), stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.addCleanup(running.kill)
        while running.poll() is None:
            self.assertNotIn("readback: b9", self.events(), "announced while the block ran")
            time.sleep(support.POLL)
        self.assertEqual(running.returncode, 0)
        self.until(lambda: "readback: b9" in self.events(),
                   what="the readback line")
        time.sleep(QUIET)
        lines = [line for line in self.events() if line.startswith("readback:")]
        self.assertEqual(lines, ["readback: b9"])
        readback = self.srv / "out" / PROJECT / "b9.txt"
        self.assertEqual(readback.read_text(encoding="utf-8"), "start\nend\n")
        self.assertFalse((self.srv / "out" / PROJECT / ".b9.txt").exists())

    def test_file_still_being_written_is_announced_once_when_it_holds_still(self):
        # The file grows by a line at each poll of the test for two polls of the loop, so
        # every two polls of the loop in that time see two sizes. The loop polls more
        # slowly than a busy host can hold the writer back, so a writer that is late
        # never leaves the file still from one poll of the loop to the next: the line
        # comes once, with the whole size.
        self.loop_poll = str(BUSY_DELAY + 1)
        writes = round(2 * float(self.loop_poll) / support.POLL)
        self.start()
        path = self.srv / "in" / PROJECT / "growing.log"
        with open(path, "wb") as stream:
            for _ in range(writes):
                stream.write(b"more\n")
                stream.flush()
                time.sleep(support.POLL)
        self.until(lambda: any("growing.log" in line for line in self.events()),
                   what="the line for growing.log")
        time.sleep(QUIET)
        lines = [line for line in self.events() if "growing.log" in line]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(f"({5 * writes}, sha256 ", lines[0])


    def test_readback_written_again_gets_a_second_line_and_after_removal_a_third(self):
        # A block run twice writes its readback twice at one path; each run is a result
        # the orchestrator must read, so each gets its own line.
        self.start()
        readback = self.srv / "out" / PROJECT / "b1.txt"
        readback.write_text("exit 1\n", encoding="utf-8")
        count = lambda: self.events().count("readback: b1")  # noqa: E731
        self.until(lambda: count() == 1, what="the first readback line")
        first = readback.stat()
        # Written again as jig run writes it, to a hidden file renamed over the old one.
        # The modification time is set back, so only the inode tells the two apart.
        hidden = readback.with_name(".b1.txt")
        hidden.write_text("exit 0\n", encoding="utf-8")
        os.utime(hidden, ns=(first.st_atime_ns, first.st_mtime_ns))
        os.replace(hidden, readback)
        self.until(lambda: count() == 2, what="the second readback line")
        # Removed, and once the loop has seen it gone, written again with the old
        # modification time: it is new even if it gets the old inode back.
        second = readback.stat()
        readback.unlink()
        time.sleep(QUIET)
        readback.write_text("exit 0\n", encoding="utf-8")
        os.utime(readback, ns=(second.st_atime_ns, second.st_mtime_ns))
        self.until(lambda: count() == 3, what="the third readback line")
        time.sleep(QUIET)
        self.assertEqual(count(), 3)

    def test_inbox_file_that_grew_gets_a_second_line(self):
        # A file that grows after its line was appended is announced again with its new size
        # and hash, so the orchestrator reads the part that came late.
        self.start()
        path = self.srv / "in" / PROJECT / "note.md"
        path.write_bytes(b"first part\n")
        first = self.inbox_line(path)
        self.until(lambda: first in self.events(), what="the first line")
        with open(path, "ab") as stream:
            stream.write(b"second part\n")
        second = self.inbox_line(path)
        self.until(lambda: second in self.events(), what="the second line")
        time.sleep(QUIET)
        self.assertEqual([line for line in self.events() if "note.md" in line],
                         [first, second])

    def test_old_record_of_paths_announces_nothing_again(self):
        # A record from before inodes were kept lists paths alone. The files at those
        # paths count as announced, so the first start after the upgrade appends only the
        # line of a file that is really new, and the record is rewritten in the new form.
        inbox = self.srv / "in" / PROJECT / "old.md"
        inbox.write_text("announced before the upgrade\n", encoding="utf-8")
        readback = self.srv / "out" / PROJECT / "b1.txt"
        readback.write_text("exit 0\n", encoding="utf-8")
        record = self.reviews / "orch" / "announced"
        record.parent.mkdir(parents=True)
        record.write_text(f"{inbox}\n{readback}\n", encoding="utf-8")
        self.start()
        new = self.srv / "in" / PROJECT / "new.md"
        new.write_bytes(b"new\n")
        line = self.inbox_line(new)
        # Had old.md or b1.txt counted as new, its line would have come first.
        self.until(lambda: line in self.events(), what="the line for new.md")
        self.assertEqual(self.events(), [line])
        # The loop writes a file into the record only after its line is in the event
        # file, so the test waits for the record of new.md as well.
        self.until(lambda: len(record.read_text(encoding="utf-8").splitlines()) == 3,
                   what="the record of new.md")
        lines = record.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3, lines)
        for entry in lines:
            self.assertRegex(entry, r"^\d+ \d+ /.+$")


class TestDelivery(OrchTestCase):
    """The delivery of one line, deliver() in lib/jig_tmux.py, which jig send uses too."""

    def deliver(self, session, text):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import jig_tmux; "
                "failure = jig_tmux.deliver(sys.argv[2], sys.argv[3]); "
                "print(failure or 'delivered'); sys.exit(1 if failure else 0)")
        return run(["python3", "-c", code, LIB, session, text], env=self.base_env())

    def open_double(self, session="demo-send"):
        created = self.tmux("new-session", "-d", "-s", session, "-x", "200", "-y", "50",
                            str(self.bin_dir / "claude"))
        self.assertEqual(created.returncode, 0, created.stderr)
        self.until(lambda: self.ready(session), what="the double's input bar")
        return session

    def test_line_of_500_characters_reaches_the_session_as_submitted(self):
        session = self.open_double()
        line = "".join("abcdefghij klmnopqrs"[index % 20] for index in range(498)) + "<>"
        self.assertEqual(len(line), 500)
        result = self.deliver(session, line)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.submitted(), [line])

    def test_nothing_is_typed_into_a_dialog(self):
        (self.home / "claude-dialog").write_text("", encoding="utf-8")
        created = self.tmux("new-session", "-d", "-s", "demo-send", "-x", "200", "-y", "50",
                            str(self.bin_dir / "claude"))
        self.assertEqual(created.returncode, 0, created.stderr)
        self.until(lambda: "Do you want to proceed?" in self.screen("demo-send"))
        result = self.deliver("demo-send", "readback: b7k2")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no input bar", result.stdout)
        self.assertFalse((self.home / "claude-answered").exists())


class FakeSession:
    """tmux and a Claude Code screen for deliver(), with no tmux and no timing.

    Typed text goes into the box. After each Enter the next captures return the
    screens in after_enter, one each, as a redraw would; after them the screen
    shows the box again, with the text kept when keeps_text is set, or a dialog
    for good when dialog_after_enter is set.
    """

    RULE = "─" * 60
    BAR = "  ⏵⏵ auto mode on (shift+tab to cycle)"

    def __init__(self, after_enter=(), keeps_text=False, dialog_after_enter=False):
        self.after_enter = after_enter
        self.keeps_text = keeps_text
        self.dialog_after_enter = dialog_after_enter
        self.box = ""
        self.enters = 0
        self.pending = []

    def tmux(self, *args):
        if "-l" in args:
            self.box += args[-1]
        elif args[-1] == "Enter":
            self.enters += 1
            self.pending = list(self.after_enter)
            if not self.keeps_text:
                self.box = ""
        return subprocess.CompletedProcess(args, 0, "", "")

    def capture(self, session):
        if self.pending:
            return self.pending.pop(0)
        if self.enters and self.dialog_after_enter:
            return DIALOG_SCREEN
        return "\n".join(["● ready", "", self.RULE, "> " + self.box, self.RULE,
                          self.BAR]) + "\n"

    def deliver(self, text):
        with mock.patch.object(jig_tmux, "tmux", self.tmux), \
                mock.patch.object(jig_tmux, "capture", self.capture):
            return jig_tmux.deliver("demo-send", text, pause=0, check=0.2)


class TestDeliveryScreens(unittest.TestCase):
    """deliver() reads the input box only from screens that show the input bar."""

    def test_blank_capture_after_enter_does_not_count_as_delivered(self):
        # The text stays in the box, but the first capture after each Enter is blank,
        # as one taken in the middle of a redraw can be. The blank screen must not
        # count as an empty box: deliver() reports the text as stuck.
        session = FakeSession(after_enter=[""], keeps_text=True)
        failure = session.deliver("inbox: stays in the box")
        self.assertEqual(failure, "the text stayed in the input box after Enter")
        self.assertEqual(session.enters, jig_tmux.ENTER_TRIES)

    def test_half_drawn_screen_after_enter_does_not_count_as_delivered(self):
        # A capture after Enter has the history but not yet the box and the input bar.
        # It must not count as an empty box either.
        session = FakeSession(after_enter=["● ready\n"], keeps_text=True)
        self.assertEqual(session.deliver("inbox: stays in the box"),
                         "the text stayed in the input box after Enter")

    def test_text_that_leaves_the_box_after_a_redraw_is_delivered(self):
        # The text is submitted, and two blank captures come before the screen with
        # the empty box. deliver() waits through them and reports success after one
        # Enter.
        session = FakeSession(after_enter=["", ""])
        self.assertIsNone(session.deliver("inbox: submitted"))
        self.assertEqual(session.enters, 1)

    def test_dialog_after_enter_gets_no_second_enter(self):
        # The text is submitted and a dialog comes up at once. The dialog has no input
        # box, so deliver() cannot see the text leave; it must fail without pressing
        # Enter again, because the dialog would take that Enter as its answer.
        session = FakeSession(dialog_after_enter=True)
        self.assertEqual(session.deliver("inbox: submitted"),
                         "session demo-send shows no input bar after Enter")
        self.assertEqual(session.enters, 1)


RULE = "─" * 60
BAR = "  ⏵⏵ auto mode on (shift+tab to cycle)"
# What Claude Code draws in an empty box by itself: a placeholder, faint, and a
# suggested prompt, in a grey of the 256 colours. Each has the cursor, in inverse video,
# on its first character.
PLACEHOLDER = '\x1b[7mT\x1b[27m\x1b[2mry "write a test for the parser"\x1b[22m'
SUGGESTION = "\x1b[7mr\x1b[27m\x1b[38;5;246mun the tests again\x1b[39m"
# The spinner line of a turn at work, just above the input box.
SPINNER = "✽ Ruminating… (18s · ↓ 1.2k tokens)"


def drawn_screen(box, above="● ready"):
    """A Claude Code screen at its input box, with the escapes of tmux capture-pane -e."""
    return "\n".join([above, "", RULE, "> " + box, RULE, BAR]) + "\n"


class TestBoxIsEmpty(unittest.TestCase):
    """box_is_empty() tells what a person typed from what Claude Code draws by itself."""

    def empty(self, box):
        return jig_tmux.box_is_empty(jig_tmux.drawn_box(drawn_screen(box)))

    def test_placeholder_and_suggestion_are_not_typed_text(self):
        # Faint or grey text after the cursor is the harness's own; the box is empty.
        self.assertTrue(self.empty(""))
        self.assertTrue(self.empty(PLACEHOLDER))
        self.assertTrue(self.empty(SUGGESTION))
        self.assertTrue(self.empty("\x1b[90mor this\x1b[39m"))
        self.assertTrue(self.empty("\x1b[38;2;153;153;153mor this\x1b[39m"))

    def test_typed_text_in_the_terminal_colour_is_typed(self):
        # Text in the terminal's own colour is typed, also with the cursor on it, after
        # it, or before a grey completion; a pasted marker is typed however it is drawn.
        self.assertFalse(self.empty("draft"))
        self.assertFalse(self.empty("\x1b[7md\x1b[27m"))
        self.assertFalse(self.empty("dr\x1b[7m \x1b[27m"))
        self.assertFalse(self.empty("fi\x1b[7mx\x1b[27m\x1b[2m the tests\x1b[22m"))
        self.assertFalse(self.empty("\x1b[2m[Pasted text #1 +40 lines]\x1b[22m"))
        self.assertFalse(self.empty("\x1b[31mred\x1b[39m"))

    def test_shell_mark_is_typed_and_a_screen_without_a_box_has_none(self):
        # "!" puts the box into shell mode, which a person did; a screen without the
        # input bar or without two rules has no box to call empty.
        self.assertFalse(jig_tmux.box_is_empty(["! "]))
        self.assertIsNone(jig_tmux.drawn_box("● ready\n"))
        self.assertIsNone(jig_tmux.drawn_box(DIALOG_SCREEN))
        self.assertIsNone(jig_tmux.drawn_box("● ready\n> \n" + BAR + "\n"))


class TestRestart(OrchTestCase):
    def test_killed_session_is_restarted_and_its_transcript_copied(self):
        self.start()
        first = self.calls()[0]["argv"]
        first_id = first[first.index("--session-id") + 1]
        self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
        self.until(lambda: len(self.calls()) == 2, what="the restart")
        self.until(self.ready, what="the restarted session's input bar")
        copied = self.reviews / "transcripts" / "orch"
        self.assertEqual([path.name for path in copied.glob("*/*.jsonl")], [f"{first_id}.jsonl"])
        second = self.calls()[1]["argv"]
        self.assertNotEqual(second[second.index("--session-id") + 1], first_id)
        self.assertEqual(second[-1], STANDING.rstrip("\n"))
        self.assertEqual(self.orch("status").returncode, 0)

    def test_3_quick_exits_stop_the_loop(self):
        (self.home / "claude-exit-now").write_text("", encoding="utf-8")
        self.orch("start")
        self.until(lambda: self.orch("status").returncode == 3,
                   what="the end of the loop")
        self.assertEqual(len(self.calls()), 3)
        self.assertIn(f"stopped: session {SESSION} exited 3 times in 10 minutes", self.log())
        self.assertIn(f"stopped: session {SESSION} exited 3 times in 10 minutes", self.tee())
        # The loop that ends looks for forks of its last session once more after the
        # fork window, and only then frees its lock, so the line is in the log by now.
        last = self.session_ids()[2]
        self.assertTrue(any(" looked again for forks of Claude Code " in line and last in line
                            for line in self.log().splitlines()), self.log())
        time.sleep(QUIET)
        self.assertEqual(len(self.calls()), 3)
        # Each Claude Code exited at once, and still the session stayed: made once,
        # respawned twice, and left with its dead pane for the next start.
        pane = self.pane()
        self.assertIsNotNone(pane, "the loop left no session")
        self.assertTrue(pane["dead"])
        self.assertEqual(self.recorded_ids(), f"{pane['id']} {self.session_ids()[2]}\n")
        self.assertEqual(self.new_sessions(), 1)


class TestSessionFolders(OrchTestCase):
    """The section Directories of the kickoff record, the approved list and the trust marks."""

    def setUp(self):
        super().setUp()
        # The project's clone gets an origin, where the kickoff tags go.
        env = self.env()
        self.origin, self.work = self.tmp / "origin.git", self.tmp / "work"
        git_ok(env, "init", "-q", "--bare", "-b", BRANCH, self.origin)
        git_ok(env, "init", "-q", "-b", BRANCH, self.work)
        git_ok(env, "-C", self.work, "remote", "add", "origin", self.origin)
        git_ok(env, "-C", self.work, "commit", "-q", "--no-verify", "--allow-empty", "-m", "a")
        git_ok(env, "-C", self.work, "push", "-q", "origin", BRANCH)
        git_ok(env, "init", "-q", "-b", BRANCH, self.clone)
        git_ok(env, "-C", self.clone, "remote", "add", "origin", self.origin)
        self.role_dirs = [str(self.home / "ws" / "prompts" / PROJECT), str(self.reviews),
                          *(str(self.srv / part / PROJECT) for part in ("in", "out", "blocks"))]
        self.state = self.home / ".claude.json"

    def push_directories(self, number, *lines):
        text = "\n".join(["# Kickoff record", "", "## Directories", "", *lines, ""])
        push_kickoff(self.env(), self.work, number, text)

    def added(self, call):
        argv = self.calls()[call]["argv"]
        return [argv[index + 1] for index, word in enumerate(argv) if word == "--add-dir"]

    def marked(self):
        projects = json.loads(self.state.read_text(encoding="utf-8"))["projects"]
        return sorted(folder for folder, entry in projects.items()
                      if entry == {"hasTrustDialogAccepted": True})

    def in_process(self):
        """Return the supervisor of the project, run in this process on the fixture."""
        return load_orch().Orch(PROJECT)

    def test_start_reads_the_section_and_marks_every_folder_it_passes(self):
        notes = self.tmp / "notes"
        notes.mkdir()
        self.push_directories(1, f"orchestrator: {notes}", f"orchestrator: ~/ws/src/{PROJECT}",
                              f"orchestrator: {self.tmp}/missing", f"implementer: {self.tmp}")
        result = self.start()
        self.assertEqual(result.stderr.splitlines(), [
            "jig: cannot read line 6 of the section Directories of the kickoff record; "
            "line ignored"])
        self.assertEqual(self.added(0), [*self.role_dirs, str(notes)])
        folders = [str(self.clone), *self.role_dirs, str(notes)]
        trust = [line for line in result.stdout.splitlines() if line.startswith("trust ")]
        self.assertEqual(trust, [f"trust orchestrator {folder}: trusted" for folder in folders])
        self.assertEqual(self.marked(), sorted(folders))

    def test_loop_reads_the_section_again_before_each_session_after_an_exit(self):
        self.start()
        self.assertEqual(self.added(0), self.role_dirs)
        before = self.state.stat()
        # A restart with every mark there writes nothing and logs no trust line.
        self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
        self.until(lambda: len(self.calls()) == 2, what="the first restart")
        self.assertEqual((self.state.stat().st_ino, self.state.stat().st_mtime_ns),
                         (before.st_ino, before.st_mtime_ns))
        self.assertNotIn(" trust ", self.log())
        # A new kickoff tag adds a folder and a line jig cannot read; the next session
        # gets the folder, marked first, and the log gets both lines.
        data = self.tmp / "data"
        data.mkdir()
        self.push_directories(1, f"orchestrator: {data}", "orchestrator: data")
        self.until(self.ready, what="the restarted session's input bar")
        self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
        self.until(lambda: len(self.calls()) == 3, what="the second restart")
        self.assertEqual(self.added(2), [*self.role_dirs, str(data)])
        self.assertIn(str(data), self.marked())
        log = self.log()
        self.assertIn(f" trust orchestrator {data}: trusted\n", log)
        self.assertIn(" jig: cannot read line 6 of the section Directories of the kickoff "
                      "record; line ignored\n", log)
        self.assertLess(log.index(f"trust orchestrator {data}"),
                        log.rindex("started session"))

    def refuse_reviews(self):
        """Patch the approved list so that it lacks the reviews folder that is passed."""
        real = jig_dirs.approved_list

        def without_reviews(*args, **kwargs):
            return [folder for folder in real(*args, **kwargs)
                    if folder != f"~/ws/reviews/{PROJECT}"]

        return mock.patch.object(jig_dirs, "approved_list", without_reviews)

    def test_start_refuses_a_folder_outside_the_approved_list_and_starts_no_loop(self):
        with mock.patch.dict(os.environ, self.base_env(), clear=True), self.refuse_reviews():
            orch = self.in_process()
            with self.assertRaises(Exception) as raised:
                orch.start()
        self.assertEqual(str(raised.exception),
                         f"refused: folders: ~/ws/reviews/{PROJECT} is not in the approved "
                         f"list of the folders of orchestrator; no session was started")
        self.assertFalse(self.loop_runs())
        self.assertEqual(self.calls(), [])
        self.assertIsNone(self.pane())
        self.assertFalse(self.state.exists())

    def test_a_conf_file_without_the_orchestrator_account_still_passes_its_folders(self):
        # A hand-written conf file with no ORCH_ACCOUNT line: the supervisor takes the
        # orchestrator account, and its own folders are in the approved list of that
        # account, so the start finds no folder to refuse.
        conf = self.home / ".config" / "jig" / f"{PROJECT}.conf"
        text = conf.read_text(encoding="utf-8")
        conf.write_text("".join(line for line in text.splitlines(keepends=True)
                                if not line.startswith("ORCH_ACCOUNT=")), encoding="utf-8")
        said = []
        with mock.patch.dict(os.environ, self.base_env(), clear=True):
            orch = self.in_process()
            passed, refused = orch.prepare(said.append, said.append)
        self.assertEqual(orch.account, "orchestrator")
        self.assertIsNone(refused)
        self.assertEqual(passed, self.role_dirs)
        self.assertEqual(self.marked(), sorted([str(self.clone), *self.role_dirs]))

    def test_prepare_sets_all_marks_of_a_start_with_one_rename(self):
        # The -dev clone and the role's folders have no mark: one new file goes into
        # place for all of them, so a session's write can be lost only once.
        renames = []
        real_replace = os.replace

        def replace(source, target):
            renames.append(target)
            real_replace(source, target)

        with mock.patch.dict(os.environ, self.base_env(), clear=True), \
                mock.patch.object(os, "replace", replace):
            orch = self.in_process()
            passed, refused = orch.prepare(lambda line: None, lambda line: None)
        self.assertIsNone(refused)
        self.assertEqual(len(renames), 1)
        self.assertEqual(self.marked(), sorted([str(self.clone), *passed]))

    def test_loop_starts_no_session_at_a_refused_folder_and_logs_it(self):
        # The test before each session the loop starts after an exit: no session, and
        # the refusal as the result, which ends the loop.
        with mock.patch.dict(os.environ, self.base_env(), clear=True), self.refuse_reviews():
            orch = self.in_process()
            orch.state.mkdir(parents=True, exist_ok=True)
            refusal = orch.launch(None)
        self.assertEqual(refusal, f"~/ws/reviews/{PROJECT} is not in the approved list of the "
                                  f"folders of orchestrator; no session was started")
        self.assertEqual(self.calls(), [])
        self.assertIsNone(self.pane())


class TestSessionPane(OrchTestCase):
    """The session outlives each Claude Code in it, and the loop touches only its own."""

    def test_session_that_exits_is_respawned_in_the_same_pane(self):
        # Claude Code exits while the loop runs. The loop starts the next one in the
        # same pane of the same tmux session, with a new Claude Code ID in the pane's
        # command, a second start line in the event file, the record of both IDs, and
        # the tee still fed by the pane.
        self.start()
        before = self.pane()
        self.end_claude()
        self.until(lambda: len(self.calls()) == 2, what="the respawn")
        self.until(self.ready, what="the respawned session's input bar")
        first, second = self.session_ids()
        after = self.pane()
        self.assertEqual((after["id"], after["dead"]), (before["id"], False))
        self.assertIn(f"--session-id {second}", after["command"])
        self.assertNotIn(first, after["command"])
        self.assertEqual(self.event_lines(), [f"start {first}", f"start {second}"])
        self.assertEqual(self.recorded_ids(), f"{before['id']} {second}\n")
        self.assertEqual(self.new_sessions(), 1)
        size = len(self.tee())
        self.until(lambda: len(self.tee()) > size,
                   what="new output of the respawned pane in the tee")

    def test_attached_client_stays_across_the_respawn_and_the_stop(self):
        # A tmux client in control mode, attached as a person would be, is still listed
        # by tmux after Claude Code exits and the loop respawns the pane, and after
        # jig orch stop.
        self.start()
        output = open(self.tmp / "control-client.out", "wb")
        self.addCleanup(output.close)
        client = subprocess.Popen([str(self.bin_dir / "tmux"), "-C", "attach", "-t",
                                   f"={SESSION}"], stdin=subprocess.PIPE, stdout=output,
                                  stderr=subprocess.STDOUT, env=self.base_env())

        def detach():
            client.stdin.close()
            try:
                client.wait(5)
            except subprocess.TimeoutExpired:
                client.kill()
                client.wait()

        self.addCleanup(detach)

        def attached():
            listed = self.tmux("list-clients", "-t", f"={SESSION}", "-F", "#{client_pid}")
            return listed.stdout.split() == [str(client.pid)]

        self.until(attached, what="the attached client")
        self.end_claude()
        self.until(lambda: len(self.calls()) == 2, what="the respawn")
        self.until(self.ready, what="the respawned session's input bar")
        self.assertTrue(attached(), "the client left at the respawn")
        self.assertEqual(self.orch("stop").returncode, 0)
        self.assertTrue(self.pane()["dead"])
        self.assertTrue(attached(), "the client left at the stop")
        self.assertIsNone(client.poll())

    def test_start_refuses_and_stop_leaves_a_session_that_is_not_its_own(self):
        # After a stop, two sessions under the loop's name that are not its own, each
        # with a dead pane: the loop's session after a person ran a command with another
        # Claude Code ID in its pane, then a new session of a person whose command names
        # the recorded Claude Code ID. Start refuses each with a line that names it and
        # starts no loop, and stop leaves the pane as it was.
        self.start()
        self.assertEqual(self.orch("stop").returncode, 0)
        for case in ("other Claude Code ID", "other tmux ID"):
            with self.subTest(case):
                if case == "other Claude Code ID":
                    self.respawn_as_a_person(f"true --session-id {uuid.uuid4()}")
                else:
                    recorded = self.recorded_ids().split()[1]
                    # A second session keeps the server up; a new server would number
                    # its sessions from the start and give the loop's tmux ID again.
                    self.tmux("new-session", "-d", "-s", "keeper", "sleep 60")
                    self.tmux("kill-session", "-t", f"={SESSION}")
                    # One tmux call makes the session and keeps its pane when the
                    # command exits, so that a busy host cannot let the command end
                    # and take the session with it before the option is set.
                    self.tmux("new-session", "-d", "-s", SESSION,
                              f"true --session-id {recorded}", ";", "set-option", "-w",
                              "-t", f"={SESSION}:", "remain-on-exit", "on")
                self.until(lambda: self.pane()["dead"], what="the end of the person's command")
                before = self.pane()
                result = self.orch("start")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"tmux session {SESSION} is not the loop's own", result.stderr)
                self.assertEqual(self.orch("status").returncode, 3)
                stopped = self.orch("stop")
                self.assertEqual(stopped.returncode, 0, stopped.stderr)
                self.assertIn("left it as it is", stopped.stdout)
                self.assertEqual(self.pane(), before)
                self.assertEqual(len(self.calls()), 1)

    def test_loop_leaves_a_session_that_is_not_its_own(self):
        # While the loop runs, a person runs another command in the pane. With that
        # command live, stop ends the loop and leaves it running. Started again, the
        # loop sees the person's command exit, respawns nothing, logs why and stops.
        self.start()
        other_id = str(uuid.uuid4())
        self.respawn_as_a_person(f"bash -c 'sleep 60' --session-id {other_id}")
        person = self.pane()
        stopped = self.orch("stop")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertIn("left it as it is", stopped.stdout)
        self.assertEqual(self.pane(), person)
        self.assertIn(f"tmux session {SESSION} is not the loop's own", self.log())
        # The loop's own session again, and then a command of the person that exits.
        self.tmux("kill-session", "-t", f"={SESSION}")
        self.start()
        calls = len(self.calls())
        self.respawn_as_a_person(f"sleep 0.5; true --session-id {other_id}")
        self.until(lambda: self.orch("status").returncode == 3,
                   what="the end of the loop")
        self.assertIn(f"stopped: tmux session {SESSION} is not the loop's own", self.log())
        self.assertEqual(len(self.calls()), calls)
        pane = self.pane()
        self.assertTrue(pane["dead"])
        self.assertIn(other_id, pane["command"])

    def test_status_prints_the_pane_and_whether_the_session_is_its_own(self):
        # Status names the state of the pane and the result of the own-session test,
        # with a loop and without one, and keeps its exit codes: 0 with a loop, 3
        # without. Along the way: no session, the loop's live session, the same with
        # its loop killed, after stop, and with a person's command in the pane.
        status = self.orch("status")
        self.assertEqual(status.returncode, 3)
        self.assertIn(f"session {SESSION}: pane none, not its own", status.stdout)
        self.start()
        status = self.orch("status")
        self.assertEqual(status.returncode, 0)
        self.assertIn(f"session {SESSION}: pane live, its own", status.stdout)
        # A loop that dies leaves its Claude Code running: start refuses that live
        # pane, and stop ends Claude Code itself.
        os.kill(self.loop_pid(), signal.SIGKILL)
        self.until(lambda: self.orch("status").returncode == 3, what="the end of the loop")
        status = self.orch("status")
        self.assertIn(f"session {SESSION}: pane live, its own", status.stdout)
        refused = self.orch("start")
        self.assertEqual(refused.returncode, 1)
        self.assertIn(f"tmux session {SESSION} exists with a live pane, and no loop runs",
                      refused.stderr)
        self.assertEqual(self.orch("stop").returncode, 0)
        status = self.orch("status")
        self.assertEqual(status.returncode, 3)
        self.assertIn(f"session {SESSION}: pane dead, its own", status.stdout)
        self.respawn_as_a_person(f"bash -c 'sleep 60' --session-id {uuid.uuid4()}")
        status = self.orch("status")
        self.assertEqual(status.returncode, 3)
        self.assertIn(f"session {SESSION}: pane live, not its own", status.stdout)


class TestLateReplyToAStart(OrchTestCase):
    """A start or a respawn that tmux carries out after the loop's time limit for it."""

    # Short, so that the late call passes the limit soon; the double replies after
    # LATE_REPLY seconds.
    tmux_seconds = str(TMUX_LIMIT)

    def shown(self, *args):
        return self.tmux(*args).stdout.strip()

    def test_late_respawn_is_claimed_once_its_pane_runs_with_the_new_id(self):
        # The respawn after an exit gives no reply in time, but its pane runs with the
        # new Claude Code ID. The loop then records that ID, so that at the next exit it
        # respawns the pane again and does not stop over a session it takes for a
        # stranger's.
        self.start()
        tmux_id = self.pane()["id"]
        (self.home / "tmux-late").touch()
        self.end_claude()
        self.until(lambda: len(self.calls()) == 2, what="the late respawn")
        self.until(self.ready, what="the respawned session's input bar")
        self.until(lambda: "after the late reply of tmux" in self.log(),
                   what="the claim of the late respawn")
        self.assertIn("no reply of tmux to the respawn", self.log())
        second = self.session_ids()[1]
        self.assertEqual(self.recorded_ids(), f"{tmux_id} {second}\n")
        self.end_claude()
        self.until(lambda: len(self.calls()) == 3, what="the respawn after the next exit")
        self.assertNotIn("not the loop's own", self.log())
        self.assertTrue(self.loop_runs())

    def test_late_new_session_gets_its_record_option_and_tee_once_it_runs(self):
        # The first new-session of the loop gives no reply in time, but its pane runs
        # with the Claude Code ID that the loop made. Once the loop reads that pane, the
        # record holds the pane's tmux ID and that Claude Code ID, the pane stays when
        # it dies, and it feeds the tee; an exit then gets a respawn in the same pane.
        (self.home / "tmux-late").touch()
        self.start()
        self.until(lambda: "after the late reply of tmux" in self.log(),
                   what="the claim of the late start")
        self.assertIn("no reply of tmux to the start", self.log())
        first = self.session_ids()[0]
        self.assertEqual(self.recorded_ids(), f"{self.pane()['id']} {first}\n")
        target = f"={SESSION}:"
        self.assertEqual(self.shown("show-options", "-w", "-v", "-t", target,
                                    "remain-on-exit"), "on")
        self.assertEqual(self.shown("display-message", "-p", "-t", target,
                                    "#{pane_pipe}"), "1")
        self.end_claude()
        self.until(lambda: len(self.calls()) == 2, what="the respawn after the exit")
        self.assertEqual(self.new_sessions(), 1)


class TestEventFile(OrchTestCase):
    def test_start_line_goes_into_the_event_file_before_the_session_starts(self):
        # Each start of a session, the first and the one after the session was killed,
        # appends "start <ID>" with the ID that the loop gives Claude Code. Each line is
        # in the file already when the tmux session is made.
        self.start()
        self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
        self.until(lambda: len(self.calls()) == 2, what="the restart")
        self.until(self.ready, what="the restarted session's input bar")
        first, second = self.session_ids()
        self.assertEqual(self.event_lines(), [f"start {first}", f"start {second}"])
        made = self.read(self.home / "events-at-new-session").split("--\n")
        self.assertEqual(made[:2], [f"start {first}\n", f"start {first}\nstart {second}\n"])

    def test_restart_leaves_the_old_events_between_the_last_two_start_lines(self):
        # An inbox file lands while the first session runs, the session is killed and
        # started again, and a readback lands after that. The once-read of the watcher
        # gives the inbox line, the events of the old session, and the follow read
        # starts with the readback line.
        self.start()
        path = self.srv / "in" / PROJECT / "note.md"
        path.write_text("hello\n", encoding="utf-8")
        inbox = self.inbox_line(path)
        self.until(lambda: self.events() == [inbox], what="the inbox line")
        self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
        self.until(lambda: len(self.calls()) == 2, what="the restart")
        (self.srv / "out" / PROJECT / "b1.txt").write_text("exit 0\n", encoding="utf-8")
        self.until(lambda: "readback: b1" in self.events(), what="the readback line")
        first, second = self.session_ids()
        self.assertEqual(self.event_lines(),
                         [f"start {first}", inbox, f"start {second}", "readback: b1"])
        old = self.orch("events", "--old")
        self.assertEqual((old.returncode, old.stdout), (0, f"{inbox}\n"))
        watcher = start_watcher(self, self.base_env())
        self.assertEqual(read_line(watcher.stdout, LIMIT), b"readback: b1\n")

    def test_no_event_is_typed_into_the_session(self):
        # An inbox file and a readback land while the session waits at an empty input
        # box. Both lines go into the event file, and tmux gets no send-keys call, so
        # the box stays empty and the session submits nothing.
        self.start()
        path = self.srv / "in" / PROJECT / "note.md"
        path.write_text("hello\n", encoding="utf-8")
        (self.srv / "out" / PROJECT / "b1.txt").write_text("exit 0\n", encoding="utf-8")
        self.until(lambda: len(self.events()) == 2, what="both lines")
        time.sleep(QUIET)
        self.assertEqual(sorted(self.events()), sorted([self.inbox_line(path), "readback: b1"]))
        self.assertEqual(self.keys_sent(), [])
        self.assertEqual(self.submitted(), [])
        # The double draws the box between two rules; an empty box holds only its mark.
        self.assertRegex(self.screen(), f"{'─' * 60}\n> ?\n{'─' * 60}")

    def test_append_that_fails_is_logged_once_and_tried_again_in_order(self):
        # The event file cannot be written: a directory stands at its path. Two inbox
        # files land; the loop logs the failure once, to the tee and its log, and holds
        # both lines. Once the directory is gone, both lines arrive, in the order the
        # files came, each once.
        self.start()
        self.event_file().unlink()
        self.event_file().mkdir()
        first = self.srv / "in" / PROJECT / "first.md"
        first.write_text("one\n", encoding="utf-8")
        self.until(lambda: "cannot append" in self.log(), what="the failure")
        second = self.srv / "in" / PROJECT / "second.md"
        second.write_text("two\n", encoding="utf-8")
        time.sleep(QUIET)
        self.assertEqual(self.log().count("cannot append"), 1, self.log())
        self.assertIn("cannot append", self.tee())
        self.event_file().rmdir()
        lines = [self.inbox_line(first), self.inbox_line(second)]
        self.until(lambda: self.events() == lines, what="both lines after the failure")
        time.sleep(QUIET)
        self.assertEqual(self.event_lines(), lines)

    def test_file_whose_line_a_stop_drops_is_announced_once_at_the_next_start(self):
        # The event file cannot be written, so the lines of an inbox file and a
        # readback wait in the queue, and the loop stops before it can append them.
        # Neither file is in the written record then, so the next start appends the
        # line of each, once and in the order the files came.
        self.start()
        self.event_file().unlink()
        self.event_file().mkdir()
        note = self.srv / "in" / PROJECT / "note.md"
        note.write_text("one\n", encoding="utf-8")
        self.until(lambda: "cannot append" in self.log(), what="the failure")
        (self.srv / "out" / PROJECT / "b1.txt").write_text("exit 0\n", encoding="utf-8")
        time.sleep(QUIET)
        self.assertEqual(self.orch("stop").returncode, 0, self.log())
        self.until(lambda: not self.alive(), what="the end of the session")
        self.assertNotIn(str(note), self.read(self.reviews / "orch" / "announced"))
        self.event_file().rmdir()
        self.start()
        lines = [self.inbox_line(note), "readback: b1"]
        self.until(lambda: self.events() == lines,
                   what="both lines after the restart")
        time.sleep(QUIET)
        self.assertEqual(self.events(), lines)


# A process that only waits; the arguments after the code are what the loop reads.
WAITER = [sys.executable, "-c", "import time; time.sleep(120)"]


class ForkTestCase(OrchTestCase):
    """Helpers for the tests of the processes that carry on a session that exited."""

    def process(self, *arguments):
        """Start a waiting process with these arguments; the cleanup ends it."""
        child = subprocess.Popen([*WAITER, *arguments], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.end_process, child)
        return child

    def end_process(self, child):
        if child.poll() is None:
            child.kill()
        child.wait()

    def first_id(self):
        argv = self.calls()[0]["argv"]
        return argv[argv.index("--session-id") + 1]

    def restart(self):
        self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
        self.until(lambda: len(self.calls()) == 2, what="the restart")
        self.until(self.ready, what="the restarted session's input bar")

    def assert_ended(self, child, old, seconds=LIMIT):
        self.until(lambda: child.poll() is not None, seconds=seconds,
                   what=f"the end of pid {child.pid}")
        self.assertEqual(child.returncode, -signal.SIGTERM)
        self.assertIn(f"sent SIGTERM to pid {child.pid}, a fork of the old Claude Code "
                      f"session {old}", self.log())


class TestForks(ForkTestCase):
    """The loop ends each process that carries on the session that exited, and no other."""

    # The window closes a second after the restart, so that a test can wait it out.
    fork_window = "1"

    def test_fork_that_resumes_the_old_transcript_ends_when_the_session_exits(self):
        # A fork as Claude Code starts it, with the path of the old transcript, runs
        # when the session exits; the loop ends it and logs its pid with the old ID.
        self.start()
        old = self.first_id()
        fork = self.process("--fork-session", "--resume",
                            str(self.home / ".claude" / "projects" / "x" / f"{old}.jsonl"))
        self.restart()
        self.assert_ended(fork, old)

    def test_process_that_resumes_the_bare_old_id_ends(self):
        self.start()
        old = self.first_id()
        fork = self.process("--resume", old)
        self.restart()
        self.assert_ended(fork, old)

    def test_other_resumes_and_plain_processes_still_run_after_the_window(self):
        # Beside a fork of the old session, which shows that the loop looked, run a
        # process that resumes another session and one that names the old ID without
        # --resume; both still run after the window has closed, and the log names
        # neither.
        self.start()
        old = self.first_id()
        fork = self.process("--resume", old)
        # Session IDs here are joined from their groups so that jig privacy scan,
        # which reads test files before a release, finds no whole UUID in them.
        other_id = "-".join(["0b9e7c52", "6a40", "4d0f", "9a43", "3c1f5f6f0e11"])
        other = self.process("--fork-session", "--resume", f"/tmp/x/{other_id}.jsonl")
        plain = self.process("--session-id", old, f"{old}.jsonl")
        self.restart()
        self.assert_ended(fork, old)
        time.sleep(float(self.fork_window) + QUIET)
        self.assertIsNone(other.poll())
        self.assertIsNone(plain.poll())
        for child in (other, plain):
            self.assertNotIn(f"pid {child.pid},", self.log())


class TestForkWithinTheWindow(ForkTestCase):
    fork_window = "30"

    def test_fork_that_starts_after_the_new_session_within_the_window_ends(self):
        # The fork shows up only once the new session runs; the loop still looks for
        # it, and ends it.
        self.start()
        old = self.first_id()
        self.restart()
        fork = self.process("--fork-session", "--resume", f"/tmp/x/{old}.jsonl")
        self.assert_ended(fork, old)


def process_state(pid):
    """Return the state letter of the process as /proc shows it, or None when it is gone."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stream:
            # The state follows the command name, which is in parentheses and may hold
            # spaces.
            return stream.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return None


class TestForksWhenTheLoopEnds(ForkTestCase):
    """A loop that ends looks for forks of its last session twice, a window apart.

    Once the loop or stop has ended, nothing else ends a fork, so a fork that ends
    with SIGTERM and a log line for it was ended by the second look.

    The fork has to start between the two looks, and a host that stalls the test for
    a whole window would start it after the second look. So the test freezes the
    process that looks with SIGSTOP as soon as the first look is in the log, starts
    the fork, and lets the process go on. When the freeze itself came later than a
    window after the first look, the second look may have passed already: the test
    lets the process finish and runs its case again, a few times at most.

    The window is longer than the time that the freeze can take on a busy host: the
    second of the log line's time that is cut off, and a delay of the test's poll for
    the line and of its wait for the stop. So the race is set up at the first try even
    on a loaded host, and a test whose tries all fail shows a fault, not the load.
    """

    fork_window = str(3 * BUSY_DELAY)
    attempts = 3

    def look_bound(self):
        """Seconds within which a frozen process that goes on takes its second look
        and ends: the window and a poll, and a delay of a busy host at the end of the
        window, at the end of the fork and at the test's own poll."""
        return float(self.fork_window) + float(POLL) + 3 * BUSY_DELAY

    def first_look(self, session_id, offset):
        """Wait for the line of the first look that names the session, and return it.

        Only the log after offset counts, so that an earlier case is not read again.
        """
        found = []

        def look():
            found[:] = [line for line in self.log()[offset:].splitlines()
                        if line.split(" ", 1)[1].startswith("looked for forks of ")
                        and session_id in line]
            return bool(found)

        self.until(look, what="the first look for forks")
        return found[0]

    def fork_between_the_looks(self, pid, session_id, offset, *arguments):
        """Start a fork with these arguments between the two looks of process pid.

        Return the fork, or None when pid could not be frozen within a window of its
        first look; pid then goes on as if the test had not touched it.
        """
        line = self.first_look(session_id, offset)
        try:
            os.kill(pid, signal.SIGSTOP)
        except ProcessLookupError:
            return None
        # A process left frozen by a failed check would hold the cleanup up.
        self.addCleanup(self.resume, pid)
        # A process that has already exited is a zombie until its parent reaps it, and
        # never stops.
        self.until(lambda: process_state(pid) in ("T", "t", "Z", "X", None),
                   seconds=self.look_bound(), what=f"the stop of pid {pid}")
        # The line's time is cut to the second, so it is at or before the write, and
        # the process began its wait for the second look only after the write.
        written = datetime.datetime.fromisoformat(line.split(" ", 1)[0]).timestamp()
        in_time = process_state(pid) in ("T", "t") \
            and time.time() - written < float(self.fork_window)
        fork = self.process(*[argument.format(session_id) for argument in arguments]) \
            if in_time else None
        self.resume(pid)
        return fork

    def resume(self, pid):
        try:
            os.kill(pid, signal.SIGCONT)
        except ProcessLookupError:
            pass

    def too_slow(self):
        self.fail(f"the test never froze the process within the window of "
                  f"{self.fork_window} s in {self.attempts} tries; log:\n{self.log()}")

    def stop_in_background(self):
        stop = subprocess.Popen([ORCH, PROJECT, "stop"], env=self.base_env(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.end_process, stop)
        return stop

    def test_stop_ends_a_fork_that_shows_up_after_the_first_look(self):
        # The loop is stopped while it runs. A fork of its last session starts only
        # after the loop's first look; the loop's second look, a window later, still
        # ends it, and stop waits for that before it returns.
        for _ in range(self.attempts):
            offset = len(self.log())
            self.start()
            old = self.session_ids()[-1]
            loop = self.loop_pid()
            stop = self.stop_in_background()
            fork = self.fork_between_the_looks(loop, old, offset, "--resume", "{}")
            out, err = stop.communicate(timeout=LIMIT)
            self.assertEqual(stop.returncode, 0, err)
            self.assertIn("jig orch: stopped the loop", out)
            if fork:
                break
        else:
            self.too_slow()
        self.assert_ended(fork, old, self.look_bound())
        self.assertIn(f"looked again for forks of Claude Code session {old}\n", self.log())

    def test_stop_of_a_dead_loop_ends_claude_and_a_fork_that_shows_up_later(self):
        # The loop died, so Claude Code still runs and no loop will look for forks.
        # Stop ends Claude Code and takes both looks itself; a fork that starts after
        # the first look is ended by the second.
        for _ in range(self.attempts):
            offset = len(self.log())
            self.start()
            old = self.session_ids()[-1]
            os.kill(self.loop_pid(), signal.SIGKILL)
            self.until(lambda: not self.loop_runs(), what="the end of the killed loop")
            stop = self.stop_in_background()
            fork = self.fork_between_the_looks(stop.pid, old, offset, "--resume", "{}")
            out, err = stop.communicate(timeout=LIMIT)
            self.assertEqual(stop.returncode, 0, err)
            self.assertIn(f"looking for forks of Claude Code session {old} for "
                          f"{self.fork_window} s", out)
            self.assertIn("jig orch: no loop runs", out)
            self.assertTrue(self.pane()["dead"])
            if fork:
                break
        else:
            self.too_slow()
        self.assert_ended(fork, old, self.look_bound())


class TestResumes(unittest.TestCase):
    """Which command lines the loop takes as a fork of a session."""

    def test_resume_needs_the_id_or_a_path_that_ends_in_it(self):
        resumes = load_orch().resumes
        # Joined from its groups so that jig privacy scan, which reads test files
        # before a release, finds no whole UUID here.
        old = "-".join(["6f1d2a3b", "0000", "4000", "8000", "000000000001"])
        self.assertTrue(resumes(["claude", "--resume", old], old))
        self.assertTrue(resumes(["claude", "--fork-session", "--resume",
                                 f"/home/a/.claude/projects/p/{old}.jsonl"], old))
        # A file name without a directory, another ID that ends the same way, an ID
        # in another argument, and --resume at the end are no fork.
        self.assertFalse(resumes(["claude", "--resume", f"{old}.jsonl"], old))
        self.assertFalse(resumes(["claude", "--resume", f"/p/x{old}.jsonl"], old))
        self.assertFalse(resumes(["claude", "--session-id", old], old))
        self.assertFalse(resumes(["claude", old, "--resume"], old))


class TestDialog(OrchTestCase):
    def test_dialog_is_reported_at_once_and_events_are_still_appended(self):
        # The session shows a dialog. The loop reports it once, to the tee and its log,
        # after the polls that the rule of a dialog counts and within one more, and
        # answers nothing. An inbox file that lands meanwhile still gets its line in the event
        # file, and no key reaches the session.
        (self.home / "tmux-count-captures").touch()
        self.start()
        (self.home / "claude-dialog").write_text("", encoding="utf-8")
        report = f"dialog: session {SESSION} shows no input bar"
        self.until(lambda: report in self.tee(), what="the dialog report")
        self.until(lambda: "reported" in self.loop_captures(),
                   what="a read of the pane by the loop after the report")
        # The polls are the loop's reads of the pane from the first with no input bar to
        # the last before the report, not seconds, so a busy host that delays the loop or
        # the redraw of the double changes no count.
        shown = self.loop_captures()
        polls = 0
        for read in reversed(shown[:shown.index("reported")]):
            if read != "nobar":
                break
            polls += 1
        # The loop reports at the read that makes the count DIALOG_POLLS; one more read
        # may come before the report reaches the log. A loop that reported at the first
        # read with no input bar would take a passing redraw for a dialog.
        self.assertGreaterEqual(polls, jig_tmux.DIALOG_POLLS, shown)
        self.assertLessEqual(polls, jig_tmux.DIALOG_POLLS + 1, shown)
        self.assertIn(report, self.log())
        path = self.srv / "in" / PROJECT / "note.md"
        path.write_text("hello\n", encoding="utf-8")
        self.until(lambda: self.events() == [self.inbox_line(path)],
                   what="the inbox line while the dialog shows")
        time.sleep(QUIET)
        self.assertFalse((self.home / "claude-answered").exists())
        self.assertEqual(self.submitted(), [])
        self.assertEqual(self.keys_sent(), [])
        self.assertEqual(self.log().count(report), 1, "the dialog was reported twice")


class TestPaneHelper(OrchTestCase):
    def test_pane_reads_again_when_tmux_answers_with_an_empty_pane_pid(self):
        # tmux answers once with exit 0 and an empty pane pid, as it can right after
        # new-session, and then with the pane. The helper returns that pane, and does
        # not take the empty reply for a session that is gone.
        self.assertEqual(self.tmux("new-session", "-d", "-s", SESSION, "sleep 600").returncode,
                         0)
        shown = self.tmux("display-message", "-p", "-t", f"={SESSION}:", "#{pane_pid}")
        (self.home / "tmux-empty-pid").touch()
        pane = self.pane()
        self.assertFalse((self.home / "tmux-empty-pid").exists(), "no empty reply was given")
        self.assertIsNotNone(pane)
        self.assertEqual(pane["pid"], int(shown.stdout))
        self.assertFalse(pane["dead"])


class ReportTestCase(OrchTestCase):
    """The project's clone is a clone of an origin repo; a second clone, the writer,
    pushes the commits that units and jig report push."""

    def setUp(self):
        super().setUp()
        self.origin = self.tmp / "origin.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", BRANCH, self.origin)
        self.writer = self.tmp / "writer"
        self.git(self.tmp, "clone", "-q", self.origin, self.writer)
        self.git(self.writer, "symbolic-ref", "HEAD", f"refs/heads/{BRANCH}")
        # The standing prompt is part of the project's tree, as in a real clone.
        shutil.copytree(self.clone, self.writer, dirs_exist_ok=True)
        self.push("the project's first commit")
        shutil.rmtree(self.clone)
        self.git(self.tmp, "clone", "-q", self.origin, self.clone)
        self.record = self.reviews / "orch" / "reported"

    def git(self, repo, *args, **extra):
        result = run(["git", "-C", repo, *args], env=self.env(**extra))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def push(self, subject, when=None):
        """Commit what the writer holds with the subject, push it, and return its hash.

        when is a git date such as "1700000000 +0000"; without it the commit is made now.
        """
        dates = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else {}
        self.git(self.writer, "add", "-A")
        self.git(self.writer, "commit", "-q", "--allow-empty", "--no-verify", "-m", subject,
                 **dates)
        self.git(self.writer, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
        return self.git(self.writer, "rev-parse", "HEAD")

    def push_log(self, unit, first_line, when=None, subject=None):
        """Push the report of a unit with the first line given, as the unit's last commit.

        A first_line of None pushes the commit without a report file.
        """
        if first_line is not None:
            path = self.writer / "impl" / "log" / f"{unit}-report.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{first_line}\njig-report: 1\nid: {unit}\n", encoding="utf-8")
        return self.push(subject or f"log: {unit}", when)

    def an_hour_ago(self):
        return f"{int(time.time()) - 3600} +0000"

    def reports(self):
        return [line for line in self.events() if line.startswith("report:")]

    def watched(self):
        """Return the commit that the loop's own ref names in the clone, or ""."""
        result = run(["git", "-C", self.clone, "rev-parse", "-q", "--verify",
                      f"refs/jig-orch/{BRANCH}"], env=self.env())
        return result.stdout.strip()

    def settle(self):
        """Wait one report poll and its delivery, for a line that should not come.

        Most tests need no such wait: one fetch queues the log commits oldest first, so a
        line that should not come would come before the line the test waits for.
        """
        time.sleep(float(REPORT_POLL) + QUIET)


class TestReportLines(ReportTestCase):
    def test_log_commit_gives_one_report_line_with_its_status(self):
        # A unit's last commit reaches origin: one line names the unit and its status,
        # and grep finds it exactly once in the event file.
        self.start()
        self.push_log("a1", "OK: the tool and its test")
        self.until(lambda: "report: a1 OK" in self.events(),
                   what="the report line")
        self.settle()
        found = run(["grep", "-c", "-x", "report: a1 OK", self.event_file()])
        self.assertEqual(found.stdout.strip(), "1", self.events())

    def test_needs_eric_report_gives_the_status_needs_eric(self):
        # The status is the text before the first colon, so the reason stays out of it.
        self.start()
        self.push_log("a1", "NEEDS ERIC: model is Sonnet 5.5, not Opus")
        self.until(lambda: self.reports(), what="the report line")
        self.assertEqual(self.reports(), ["report: a1 NEEDS ERIC"])

    def test_line_without_a_colon_is_the_status_and_a_missing_report_is_unreadable(self):
        # A first line with no colon is the status whole; a log commit whose report file
        # is not there still gets its line, with the status unreadable.
        self.start()
        self.push_log("a1", "OK")
        self.push_log("a2", None)
        expected = ["report: a1 OK", "report: a2 unreadable"]
        self.until(lambda: self.reports() == expected, what="the two lines")

    def test_report_commit_of_jig_report_gives_no_line(self):
        # jig report commits the filled report as "report: <ID>"; that is not the end of
        # a unit, so only the two log commits get lines.
        self.start()
        self.push_log("a1", "OK")
        self.until(lambda: self.reports() == ["report: a1 OK"],
                   what="the line for a1")
        self.push_log("a1", "OK: filled by jig report", subject="report: a1")
        self.push_log("a2", "OK")
        self.until(lambda: "report: a2 OK" in self.reports(),
                   what="the line for a2")
        self.assertEqual(self.reports(), ["report: a1 OK", "report: a2 OK"])

    def test_restart_of_the_loop_appends_no_report_line_twice(self):
        # A report announced by one loop is not announced by the next, and a report that
        # lands while no loop runs is announced at the next start.
        self.start()
        self.push_log("a1", "OK")
        self.until(lambda: self.reports() == ["report: a1 OK"],
                   what="the line for a1")
        self.assertEqual(self.orch("stop").returncode, 0, self.log())
        self.until(lambda: not self.alive(), what="the end of the session")
        self.push_log("a2", "OK")
        self.start()
        self.until(lambda: "report: a2 OK" in self.reports(),
                   what="the line for a2")
        self.assertEqual(self.reports(), ["report: a1 OK", "report: a2 OK"])

    def test_first_start_takes_the_log_commits_already_there_as_announced(self):
        # With no record yet, a log commit made before the loop started is old news and
        # gets no line; one made after the start does, and both go into the record.
        old = self.push_log("a1", "OK", when=self.an_hour_ago())
        self.start()
        new = self.push_log("a2", "OK")
        self.until(lambda: "report: a2 OK" in self.reports(),
                   what="the line for a2")
        self.assertEqual(self.reports(), ["report: a2 OK"])
        # The loop writes the record after it appends the line, so wait for it too.
        self.until(lambda: sorted(self.read(self.record).split()) == sorted([old, new]),
                   what="both commits in the record")

    def test_failed_first_fetch_loses_no_report(self):
        # The first fetches fail, so no record is made; a report lands meanwhile. When a
        # fetch works, that report still gets its line, the older one does not, and the
        # run of failures was logged once.
        self.script("git", GIT_DOUBLE.replace("@GIT@", shutil.which("git")))
        self.push_log("a1", "OK", when=self.an_hour_ago())
        failing = self.home / "fetch-fails"
        failing.write_text("", encoding="utf-8")
        self.start()
        failure = f"cannot fetch {BRANCH} from origin"
        self.until(lambda: failure in self.log(), what="the fetch failure")
        self.push_log("a2", "OK")
        time.sleep(3 * float(REPORT_POLL))
        self.assertEqual(self.log().count(failure), 1, self.log())
        self.assertIn("fatal: origin cannot be reached", self.log())
        self.assertIn(failure, self.tee())
        self.assertFalse(self.record.exists())
        failing.unlink()
        self.until(lambda: "report: a2 OK" in self.reports(),
                   what="the line for a2")
        self.assertEqual(self.reports(), ["report: a2 OK"])
        self.assertIn("works again", self.log())

    def test_report_line_is_appended_while_a_dialog_shows(self):
        # A unit reports while the session shows a dialog: the report line still goes
        # into the event file, and nothing answers the dialog.
        self.start()
        (self.home / "claude-dialog").write_text("", encoding="utf-8")
        self.until(lambda: "dialog: session" in self.tee(),
                   what="the dialog report")
        self.push_log("a1", "OK")
        self.until(lambda: self.reports() == ["report: a1 OK"],
                   what="the report line while the dialog shows")
        self.assertFalse((self.home / "claude-answered").exists())
        self.assertEqual(self.keys_sent(), [])



class TestBranchMove(ReportTestCase):
    """The conf file moves the project to a new version line while the loop runs."""

    NEW_LINE = "line-2"

    def conf(self):
        return self.home / ".config" / "jig" / f"{PROJECT}.conf"

    def move_conf(self):
        text = self.conf().read_text(encoding="utf-8")
        self.conf().write_text(text.replace(f"BRANCH={BRANCH}\n",
                                            f"BRANCH={self.NEW_LINE}\n"), encoding="utf-8")

    def push_new_line(self, unit, when=None):
        """Push a log commit of a unit on the new line, which starts at the old line."""
        path = self.writer / "impl" / "log" / f"{unit}-report.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"OK\njig-report: 1\nid: {unit}\n", encoding="utf-8")
        dates = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else {}
        self.git(self.writer, "add", "-A")
        self.git(self.writer, "commit", "-q", "--no-verify", "-m", f"log: {unit}", **dates)
        self.git(self.writer, "push", "-q", "origin", f"HEAD:refs/heads/{self.NEW_LINE}")
        return self.git(self.writer, "rev-parse", "HEAD")

    def test_loop_follows_the_new_branch_and_announces_only_its_new_reports(self):
        # The old line has a report from before the loop and one announced while it ran.
        # The new line starts from the old one, holds a report from before the loop
        # start and a new one, and then the conf file names it. Only the new report gets
        # a line, the move is logged once with both names, and the loop fetches the new
        # line into its own ref.
        self.push_log("a1", "OK", when=self.an_hour_ago())
        self.start()
        self.push_log("a2", "OK")
        self.until(lambda: self.reports() == ["report: a2 OK"],
                   what="the line for a2")
        self.push_new_line("b1", when=self.an_hour_ago())
        new = self.push_new_line("b2")
        self.move_conf()
        self.until(lambda: "report: b2 OK" in self.reports(),
                   what="the line for b2 on the new line")
        self.settle()
        self.assertEqual(self.reports(), ["report: a2 OK", "report: b2 OK"])
        moved = (f"branch: BRANCH of the conf file moved from {BRANCH} to {self.NEW_LINE}; "
                 f"reports now come from {self.NEW_LINE}")
        self.assertEqual(self.log().count(moved), 1, self.log())
        found = run(["git", "-C", self.clone, "rev-parse", "-q", "--verify",
                     f"refs/jig-orch/{self.NEW_LINE}"], env=self.env())
        self.assertEqual(found.stdout.strip(), new)

    def test_first_fetch_of_the_new_branch_leaves_out_what_the_old_branch_held(self):
        # In this process: the old line's ref holds a report made after the loop start
        # that is not in the record yet, as one still waiting in the queue would be. The
        # first look at the new line queues only the report that the new line alone
        # holds and that was made after the start; the other two go into the record.
        held = self.push_log("a1", "OK")
        self.git(self.clone, "fetch", "-q", "origin",
                 f"+refs/heads/{BRANCH}:refs/jig-orch/{BRANCH}")
        early = self.push_new_line("b1", when=self.an_hour_ago())
        late = self.push_new_line("b2")
        self.git(self.clone, "fetch", "-q", "origin",
                 f"+refs/heads/{self.NEW_LINE}:refs/jig-orch/{self.NEW_LINE}")
        (self.reviews / "orch").mkdir(parents=True, exist_ok=True)
        with mock.patch.dict(os.environ, self.base_env(), clear=True):
            orch = self.in_process()
            orch.reported, orch.pending, orch.queue = set(), set(), []
            orch.loop_started = time.time() - 600
            orch.moved_from, orch.branch_problem = None, None
            self.move_conf()
            orch.follow_branch()
            orch.find_reports()
        self.assertEqual(orch.watch_ref, f"refs/jig-orch/{self.NEW_LINE}")
        self.assertEqual(orch.queue, [("report: b2 OK", late)])
        self.assertEqual(orch.reported, {held, early})
        self.assertIsNone(orch.moved_from)

    def in_process(self):
        return load_orch().Orch(PROJECT)


class TestEventOrder(ReportTestCase):
    def test_each_kind_of_event_is_one_line_in_the_order_it_came(self):
        # A reminder is due at the start; then an inbox file, a readback and a unit's
        # report come one after another, each after the line before it is in the file.
        # The event file holds the start line and then each event once, in that order,
        # in the forms the session reads.
        today = datetime.date.today()
        (self.clone / "impl" / "orch" / "state.md").write_text(
            f"## Open\n\n- The login of orchestrator, act by {today}.\n", encoding="utf-8")
        self.start()
        reminder = f"reminder: The login of orchestrator, act by {today}."
        self.until(lambda: self.events() == [reminder], what="the reminder")
        path = self.srv / "in" / PROJECT / "note.md"
        path.write_text("hello\n", encoding="utf-8")
        inbox = self.inbox_line(path)
        self.until(lambda: self.events()[-1:] == [inbox], what="the inbox line")
        (self.srv / "out" / PROJECT / "b1.txt").write_text("exit 0\n", encoding="utf-8")
        self.until(lambda: self.events()[-1:] == ["readback: b1"], what="the readback line")
        self.push_log("a1", "OK: done")
        self.until(lambda: self.events()[-1:] == ["report: a1 OK"],
                   what="the report line")
        self.settle()
        self.assertEqual(self.orch("stop").returncode, 0, self.log())
        self.assertEqual(self.event_lines(), [f"start {self.session_ids()[0]}", reminder,
                                              inbox, "readback: b1", "report: a1 OK"])


class TestReportFetch(ReportTestCase):
    def refs(self):
        return {name: self.git(self.clone, "rev-parse", name)
                for name in ("HEAD", f"refs/heads/{BRANCH}", f"refs/remotes/origin/{BRANCH}")}

    def test_watch_moves_no_ref_or_fetch_head_of_the_clone(self):
        # A fetch of a person leaves FETCH_HEAD and the remote-tracking branch as they
        # are; after the loop has fetched a new log commit, both and the branch are the
        # same, and only the loop's own ref names the new commit.
        self.git(self.clone, "fetch", "-q", "origin")
        fetch_head = (self.clone / ".git" / "FETCH_HEAD").read_bytes()
        before = self.refs()
        self.start()
        commit = self.push_log("a1", "OK")
        self.until(lambda: "report: a1 OK" in self.reports(),
                   what="the report line")
        self.assertEqual(self.watched(), commit)
        self.assertEqual(self.refs(), before)
        self.assertEqual((self.clone / ".git" / "FETCH_HEAD").read_bytes(), fetch_head)

    def test_watch_beside_a_loop_of_plain_fetches(self):
        # jig wait and jig batch fetch the same clone with a plain git fetch. Run one
        # after another while the loop watches: every one exits 0, and the report line
        # arrives once.
        self.start()
        failures, count, commit = [], 0, None
        began = time.monotonic()
        while time.monotonic() - began < 3 * float(REPORT_POLL):
            result = run(["git", "-C", self.clone, "fetch", "-q", "origin", BRANCH],
                         env=self.env())
            count += 1
            if result.returncode != 0:
                failures.append(result.stderr)
            if commit is None and time.monotonic() - began > float(REPORT_POLL):
                commit = self.push_log("a1", "OK")
        self.until(lambda: "report: a1 OK" in self.reports(),
                   what="the report line")
        self.assertEqual(failures, [], f"{len(failures)} of {count} plain fetches failed")
        self.assertEqual(self.reports(), ["report: a1 OK"])
        self.assertEqual(self.watched(), commit)

    def test_stalled_fetch_does_not_stop_an_inbox_line(self):
        # The fetch hangs. An inbox line still goes out while it hangs, and the loop ends
        # the fetch at its cap, which is the report poll here, and logs that once. The
        # cap is longer than the inbox line can take on a busy host, a delay at each of
        # the two polls that see the file hold still and at the test's own poll, so the
        # line comes first even under load.
        self.report_poll = str(4 * BUSY_DELAY)
        self.script("git", GIT_DOUBLE.replace("@GIT@", shutil.which("git")))
        (self.home / "fetch-stalls").write_text("", encoding="utf-8")
        self.start()
        path = self.srv / "in" / PROJECT / "note.md"
        path.write_text("hello\n", encoding="utf-8")
        line = self.inbox_line(path)
        timeout = f"no answer within {self.report_poll} s"
        self.until(lambda: line in self.events(), what="the inbox line")
        self.assertNotIn(timeout, self.log(), "the line came only after the fetch ended")
        self.until(lambda: timeout in self.log(), what="the end of the fetch")
        time.sleep(float(self.report_poll) + QUIET)
        self.assertEqual(self.log().count(timeout), 1, self.log())


# What read_line() has read from each pipe beyond the lines it returned.
READ_AHEAD = {}


def start_watcher(test, env):
    """Start the follow read of the watcher with its output on pipes; the test's
    cleanup ends it and closes the pipes."""
    watcher = subprocess.Popen([str(ORCH), PROJECT, "events"], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def end():
        watcher.kill()
        watcher.wait()
        READ_AHEAD.pop(watcher.stdout, None)
        watcher.stdout.close()
        watcher.stderr.close()

    test.addCleanup(end)
    return watcher


def follows(watcher):
    """Say whether the follow read sleeps between two looks at the event file.

    The watcher sleeps only in that loop, after its first look, so a test that waits
    for this knows that the watcher has read the file as it is, or found it missing,
    and has its stop signals in place. A line written after that is new to it. A fixed
    wait would not tell this on a busy host, which can hold back the start of the
    watcher for seconds.
    """
    try:
        with open(f"/proc/{watcher.pid}/wchan", encoding="utf-8") as stream:
            return "nanosleep" in stream.read()
    except OSError:
        return False


def read_line(stream, seconds):
    """Return the next line of a pipe, or b"" when no whole line comes within the time.

    The pipe is read by its descriptor, not through the buffer of the file object: a
    buffered read can take two lines at once, and select would then not see the second.
    """
    descriptor = stream.fileno()
    held = READ_AHEAD.pop(stream, b"")
    deadline = time.monotonic() + seconds
    while b"\n" not in held:
        left = deadline - time.monotonic()
        ready, _, _ = select.select([descriptor], [], [], max(left, 0))
        chunk = os.read(descriptor, 4096) if ready else b""
        if not chunk:
            READ_AHEAD[stream] = held
            return b""
        held += chunk
    line, _, rest = held.partition(b"\n")
    READ_AHEAD[stream] = rest
    return line + b"\n"


class TestWatcher(TempTestCase):
    """jig orch <project> events, the session's watcher on the event file."""

    def setUp(self):
        super().setUp()
        self.path = self.home / "ws" / "reviews" / PROJECT / "orch" / "events.log"
        self.path.parent.mkdir(parents=True)

    def write(self, *lines):
        self.path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")

    def once(self):
        result = run([ORCH, PROJECT, "events", "--old"], env=self.env())
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def follow(self):
        return start_watcher(self, self.env())

    def first_lines(self, watcher, count):
        return [read_line(watcher.stdout, LIMIT).decode().rstrip("\n")
                for _ in range(count)]

    def test_once_read_gives_the_events_of_the_session_before_the_newest(self):
        # With two start lines and more, the lines between the last two; with one, the
        # lines before it; with none, nothing; with no file, nothing. Each exits 0.
        self.write("report: a1 OK", "start s1", "inbox: one", "start s2", "readback: b1",
                   "start s3", "report: a2 OK", "reminder: two", "start s4", "inbox: two")
        self.assertEqual(self.once(), ["report: a2 OK", "reminder: two"])
        self.write("report: a1 OK", "inbox: one", "start s1", "readback: b1")
        self.assertEqual(self.once(), ["report: a1 OK", "inbox: one"])
        self.write("report: a1 OK", "inbox: one")
        self.assertEqual(self.once(), [])
        self.path.unlink()
        self.assertEqual(self.once(), [])

    def test_follow_read_starts_after_the_last_start_line(self):
        # Two sessions have started; the follow read gives only the lines after the
        # second start line, then nothing more until a line is appended.
        self.write("inbox: one", "start s1", "readback: b1", "start s2", "report: a1 OK",
                   "inbox: two")
        watcher = self.follow()
        self.assertEqual(self.first_lines(watcher, 2), ["report: a1 OK", "inbox: two"])
        self.assertEqual(read_line(watcher.stdout, QUIET), b"")

    def test_follow_read_with_one_start_line_and_with_none(self):
        # One start line: the lines after it. No start line: every line from the top.
        self.write("inbox: one", "start s1", "readback: b1")
        self.assertEqual(self.first_lines(self.follow(), 1), ["readback: b1"])
        self.write("inbox: one", "readback: b1")
        self.assertEqual(self.first_lines(self.follow(), 2), ["inbox: one", "readback: b1"])

    def test_appended_line_reaches_the_pipe_of_the_running_follow_read(self):
        # The follow read runs with its output on a pipe, as under the harness tool.
        # A line appended to the file, a start line of a new session among them, comes
        # out within a few seconds while the watcher still runs.
        self.write("start s1")
        watcher = self.follow()
        self.assertTrue(wait_for(lambda: follows(watcher)), "the watcher never followed")
        for line in ("report: a1 OK", "start s2", "inbox: one"):
            with open(self.path, "a", encoding="utf-8") as stream:
                stream.write(f"{line}\n")
            began = time.monotonic()
            self.assertEqual(read_line(watcher.stdout, LIMIT), f"{line}\n".encode())
            # A poll of the follow read, a fraction of a second, with a delay of a busy
            # host at that poll and at the test's read.
            self.assertLess(time.monotonic() - began, 1 + 2 * BUSY_DELAY)
        self.assertIsNone(watcher.poll(), "the watcher ended")

    def test_follow_read_waits_for_a_missing_file(self):
        # No event file exists yet: the watcher reads it as empty, prints nothing and
        # keeps running. Once the loop writes the file, each of its lines is new and
        # comes out, the start line too.
        watcher = self.follow()
        self.assertTrue(wait_for(lambda: follows(watcher)), "the watcher never followed")
        self.assertEqual(read_line(watcher.stdout, QUIET), b"")
        self.assertIsNone(watcher.poll(), "the watcher ended")
        self.write("start s1", "reminder: one")
        self.assertEqual(self.first_lines(watcher, 2), ["start s1", "reminder: one"])

    def test_line_still_being_written_comes_out_whole(self):
        # A line arrives in two writes; the watcher prints it once, whole, after its
        # newline.
        self.write("start s1")
        watcher = self.follow()
        with open(self.path, "a", encoding="utf-8") as stream:
            stream.write("report: a1")
            stream.flush()
            self.assertEqual(read_line(watcher.stdout, QUIET), b"")
            stream.write(" OK\n")
        self.assertEqual(read_line(watcher.stdout, LIMIT), b"report: a1 OK\n")

    def test_stop_signal_ends_the_follow_read_with_no_error(self):
        self.write("start s1")
        watcher = self.follow()
        self.assertTrue(wait_for(lambda: follows(watcher)), "the watcher never followed")
        watcher.terminate()
        self.assertEqual(watcher.wait(timeout=LIMIT), 0)
        self.assertEqual(watcher.stderr.read(), b"")


# Stands in for jig wait as the child of events --next, one file of each kind for each
# unit ID, its second argument. It notes its arguments, prints two lines, and notes its
# pid only after them, so that a test that has read the pid knows the lines are out.
# Then it exits with the code in wait-exit-<ID> in HOME once that file exists, which a
# test can write at the moment it wants, or after the time limit of a test, so that a
# child that a failed test leaves behind still ends.
# Stands in for a running jig batch: its name in the arguments of the process is what
# makes it one. It only sleeps, and a test ends it when the batch should end.
BATCH_DOUBLE = "#!/usr/bin/env python3\nimport time\ntime.sleep(600)\n"

WAIT_DOUBLE = f"""#!/bin/bash
echo "$@" > "$HOME/wait-args-$2"
echo "jig wait: watching $2"
echo "$2 runs past three times its expected minutes"
echo $$ > "$HOME/wait-pid-$2"
for _ in $(seq {round(LIMIT / support.POLL)}); do
    if [ -e "$HOME/wait-exit-$2" ]; then exit "$(cat "$HOME/wait-exit-$2")"; fi
    sleep {support.POLL}
done
"""


class TestNextEvent(TempTestCase):
    """jig orch <project> events --next, the watcher that ends at the first new event."""

    def setUp(self):
        super().setUp()
        self.path = self.home / "ws" / "reviews" / PROJECT / "orch" / "events.log"
        self.path.parent.mkdir(parents=True)
        self.mark = self.path.with_name("events.mark")
        self.wait = self.tmp / "jig-wait"
        self.wait.write_text(WAIT_DOUBLE, encoding="utf-8")
        self.wait.chmod(0o755)
        # The account files of running batches and the locks of running units, so that
        # no test reads those of the host.
        self.batches = self.tmp / "batches"
        self.batches.mkdir()
        self.locks = self.tmp / "lock"
        self.locks.mkdir()
        # The prompts of the fixture rows: u1 and u2 run in the account a, u3 in b, as
        # jig batch reads the account of a row from the first line of its prompt.
        prompts = self.home / "ws" / "prompts" / PROJECT
        prompts.mkdir(parents=True)
        for unit, account in (("u1", "a"), ("u2", "a"), ("u3", "b")):
            (prompts / f"{unit}.md").write_text(
                f"# {unit}  paste into: {PROJECT}-impl-{unit} ({account}, "
                f"~/ws/src/{PROJECT}-dev)\n", encoding="utf-8")

    def append(self, *lines):
        with open(self.path, "a", encoding="utf-8") as stream:
            stream.write("".join(f"{line}\n" for line in lines))

    def start(self, *unit, **extra):
        """Start the watcher with its output on pipes; the cleanup ends it."""
        watcher = subprocess.Popen([str(ORCH), PROJECT, "events", "--next", *unit],
                                   env=self.env(JIG_ORCH_WAIT=str(self.wait),
                                                JIG_BATCH_DIR=str(self.batches),
                                                JIG_LOCK_DIR=str(self.locks), **extra),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def end():
            if watcher.poll() is None:
                watcher.kill()
                watcher.wait()
            watcher.stdout.close()
            watcher.stderr.close()

        self.addCleanup(end)
        return watcher

    def finished(self, watcher):
        """Wait for the watcher to exit 0 and return the lines it printed."""
        self.assertEqual(watcher.wait(timeout=LIMIT), 0,
                         watcher.stderr.read())
        return watcher.stdout.read().decode().splitlines()

    def until(self, test, what):
        """Wait for test() to give a true value, and return it.

        The watcher and the fixture wait are new processes, and a busy runner can hold
        them back for seconds; a check made a fixed time after their start would then
        read a file that is not there yet. The bound only stops a test that would
        otherwise hang.
        """
        value = wait_for(test)
        if not value:
            self.fail(f"{what} did not come within {LIMIT} s")
        return value

    def mark_is(self, text):
        """Wait until the mark file holds text, as the watcher writes it whole."""
        self.until(lambda: self.mark.exists() and self.mark.read_text(encoding="utf-8")
                   == text, f"the mark {text.strip()}")

    def child_pid(self, unit="u1"):
        """Wait for the fixture wait of a unit to write its pid, and return it.

        The shell writes the file in two steps, so an empty file is not yet a pid.
        """
        def pid():
            try:
                return int((self.home / f"wait-pid-{unit}").read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                return None
        return self.until(pid, "the pid of the fixture wait")

    def child_gone(self, pid):
        """Wait until the watcher has reaped its child: until then the pid answers."""
        def gone():
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False
        self.until(gone, "the end of the fixture wait")

    def assert_still_waiting(self, watcher):
        time.sleep(QUIET)
        self.assertIsNone(watcher.poll(), "the watcher ended")

    def assert_gone(self, pid):
        # The watcher reaps its child, so a pid that still answers is a child that runs.
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_lines_that_came_between_runs_are_printed_once_by_the_next_run(self):
        # The first run prints the line after the start line and exits. Two lines then
        # come while no watcher runs: the next run prints both and nothing older. A
        # third run has nothing new, waits, and prints only the line that comes next.
        self.append("inbox: old", "start s1", "report: a1 OK")
        self.assertEqual(self.finished(self.start()), ["report: a1 OK"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "3\n")
        self.append("inbox: one", "readback: b1")
        self.assertEqual(self.finished(self.start()), ["inbox: one", "readback: b1"])
        watcher = self.start()
        self.assert_still_waiting(watcher)
        self.append("report: a2 OK")
        self.assertEqual(self.finished(watcher), ["report: a2 OK"])

    def test_a_missing_mark_or_one_beyond_the_file_starts_after_the_last_start_line(self):
        self.append("report: a1 OK", "start s1", "inbox: old", "start s2", "inbox: new")
        self.assertEqual(self.finished(self.start()), ["inbox: new"])
        self.mark.write_text("99\n", encoding="utf-8")
        self.assertEqual(self.finished(self.start()), ["inbox: new"])

    def test_hourly_update_lines_alone_move_the_mark_and_do_not_end_it(self):
        # Two clock ticks come after the mark: the watcher prints nothing and runs on,
        # with the mark past them. The next event comes out alone, without the tick
        # that came with it.
        self.append("start s1")
        watcher = self.start()
        self.append("hourly update", "hourly update")
        self.mark_is("3\n")
        self.assert_still_waiting(watcher)
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "3\n")
        self.append("hourly update", "report: a1 OK")
        self.assertEqual(self.finished(watcher), ["report: a1 OK"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "5\n")

    def test_a_wait_that_ends_without_a_report_gives_its_output_and_its_line(self):
        # The fixture wait exits with the code of a unit that runs too long. Its whole
        # output comes first, then the one line with its last line of output, and the
        # mark does not move.
        self.append("start s1")
        (self.home / "wait-exit-u1").write_text("4\n", encoding="utf-8")
        lines = self.finished(self.start("u1"))
        self.assertEqual(lines, ["jig wait: watching u1",
                                 "u1 runs past three times its expected minutes",
                                 "jig wait u1 exit 4: u1 runs past three times its "
                                 "expected minutes"])
        self.assertEqual((self.home / "wait-args-u1").read_text(encoding="utf-8"),
                         f"{PROJECT} u1\n")
        self.assertFalse(self.mark.exists())

    def test_two_units_each_get_a_wait_and_the_one_that_ends_alone_is_printed(self):
        # The first unit has new minutes, which its wait gets as --expected; the second
        # has none. Both waits have printed their lines when the second ends with the
        # timeout code: only its own output and line come out, and the wait of the
        # first unit, which still runs, is gone when the watcher has exited.
        self.append("start s1")
        watcher = self.start("u1:25", "u2")
        first = self.child_pid("u1")
        self.child_pid("u2")
        (self.home / "wait-exit-u2").write_text("4\n", encoding="utf-8")
        self.assertEqual(self.finished(watcher),
                         ["jig wait: watching u2",
                          "u2 runs past three times its expected minutes",
                          "jig wait u2 exit 4: u2 runs past three times its "
                          "expected minutes"])
        self.assert_gone(first)
        self.assertEqual((self.home / "wait-args-u1").read_text(encoding="utf-8"),
                         f"{PROJECT} u1 --expected 25\n")
        self.assertEqual((self.home / "wait-args-u2").read_text(encoding="utf-8"),
                         f"{PROJECT} u2\n")

    def test_minutes_that_are_not_a_whole_number_above_zero_are_a_usage_error(self):
        # Each bad value comes after a good unit ID: the watcher exits 2 before it
        # starts any wait, so no fixture wait notes its arguments.
        self.append("start s1", "inbox: one")
        for word in ("u2:0", "u2:x", "u2:", "u2:-3", "u2:2.5", "u2:+4", "u2:5:6"):
            with self.subTest(word=word):
                result = subprocess.run(
                    [str(ORCH), PROJECT, "events", "--next", "u1", word],
                    env=self.env(JIG_ORCH_WAIT=str(self.wait)), capture_output=True,
                    timeout=COMMAND_LIMIT, check=False)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, b"")
        self.assertEqual(sorted(path.name for path in self.home.glob("wait-*")), [])
        self.assertFalse(self.mark.exists())

    def test_a_start_line_after_the_mark_is_printed_and_ends_the_run(self):
        # A new session starts while no watcher runs: the next run prints its start
        # line and ends. A watcher that still runs when the next session starts ends
        # at that start line too, so that it takes no event of the new session.
        self.append("start s1", "inbox: one")
        self.assertEqual(self.finished(self.start()), ["inbox: one"])
        self.append("start s2")
        self.assertEqual(self.finished(self.start()), ["start s2"])
        watcher = self.start()
        self.assert_still_waiting(watcher)
        self.append("start s3")
        self.assertEqual(self.finished(watcher), ["start s3"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "4\n")

    def test_a_mark_file_that_is_not_one_whole_number_is_as_no_mark_file(self):
        # A mark of +1 or of two numbers would read as a number to a lax parse and
        # print the old start line again; each such mark counts as no mark, so only
        # the line after the last start line comes out.
        self.append("report: a1 OK", "start s1", "inbox: new")
        for text in ("+1\n", "1 2\n", "one\n", "", "\u0661\n"):
            with self.subTest(mark=text):
                self.mark.write_text(text, encoding="utf-8")
                self.assertEqual(self.finished(self.start()), ["inbox: new"])
                self.assertEqual(self.mark.read_text(encoding="utf-8"), "3\n")

    def test_a_wait_that_ends_at_a_report_gives_no_line_and_no_exit(self):
        # The report wakes the session through its own event line, which the watcher
        # then prints alone. The watcher must run on after it has reaped the wait
        # that exited 0, so the test waits for that reap before it looks.
        self.append("start s1")
        (self.home / "wait-exit-u1").write_text("0\n", encoding="utf-8")
        watcher = self.start("u1")
        self.child_gone(self.child_pid())
        self.assert_still_waiting(watcher)
        self.append("report: u1 OK")
        self.assertEqual(self.finished(watcher), ["report: u1 OK"])

    def test_the_child_wait_ends_with_the_watcher(self):
        # Once when an event ends the watcher, once at SIGTERM: each time the child
        # that still slept is gone when the watcher has exited.
        self.append("start s1")
        for ending in ("event", "signal"):
            with self.subTest(ending=ending):
                pid_file = self.home / "wait-pid-u1"
                pid_file.unlink(missing_ok=True)
                watcher = self.start("u1")
                pid = self.child_pid()
                if ending == "event":
                    self.append("inbox: one")
                    self.assertEqual(self.finished(watcher), ["inbox: one"])
                else:
                    watcher.terminate()
                    self.assertEqual(self.finished(watcher), [])
                self.assert_gone(pid)

    def run_batch(self, *units, text=None):
        """Start a fake jig batch with a batch file of the given row IDs, and its account
        files of the accounts a and b, which name the batch file by a path relative to
        the folder the batch runs in. Return the process; the cleanup ends it."""
        folder = self.tmp / "batch-run"
        folder.mkdir(exist_ok=True)
        rows = "".join(f"{unit}\t~/ws/prompts/{PROJECT}/{unit}.md\t30\t-\n" for unit in units)
        (folder / "rows.tsv").write_text(rows if text is None else text, encoding="utf-8")
        batch = self.fake_batch(folder)
        for account in ("a", "b"):
            self.account_file(account).write_text(f"{batch.pid} rows.tsv\n",
                                                  encoding="utf-8")
        return batch

    def fake_batch(self, folder):
        """Start a process that counts as a running jig batch; the cleanup ends it."""
        script = self.tmp / "bin" / "jig-batch"
        script.parent.mkdir(exist_ok=True)
        script.write_text(BATCH_DOUBLE, encoding="utf-8")
        script.chmod(0o755)
        batch = subprocess.Popen([str(script)], cwd=folder)

        def end():
            if batch.poll() is None:
                batch.kill()
                batch.wait()

        self.addCleanup(end)
        return batch

    def account_file(self, account):
        return self.batches / f"{PROJECT}-{account}"

    def test_an_ok_report_of_a_batch_row_is_held_until_a_report_that_is_not_ok(self):
        # The OK report of a row needs no step, so the watcher runs on with the mark
        # before it; the clock tick before it moves the mark once the watcher has read
        # the line. The NEEDS SPEC report of the next row ends it: both lines come out,
        # in the order of the file, and the mark is after both.
        self.run_batch("u1", "u2")
        self.append("start s1")
        watcher = self.start()
        self.append("hourly update", "report: u1 OK")
        self.mark_is("2\n")
        self.assert_still_waiting(watcher)
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "2\n")
        self.append("report: u2 NEEDS SPEC: IQ-1")
        self.assertEqual(self.finished(watcher), ["report: u1 OK",
                                                  "report: u2 NEEDS SPEC: IQ-1"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "4\n")

    def test_the_end_line_of_the_batch_comes_out_with_the_held_line(self):
        # An OK report with a note is held as well; the end line of the batch then
        # ends the watcher with it. A clock tick between them is left out, as always.
        self.run_batch("u1")
        self.append("start s1")
        watcher = self.start()
        self.append("report: u1 OK: one test skipped", "hourly update")
        self.assert_still_waiting(watcher)
        self.append("batch: rows.tsv ended: 0")
        self.assertEqual(self.finished(watcher), ["report: u1 OK: one test skipped",
                                                  "batch: rows.tsv ended: 0"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "4\n")

    def test_a_report_outside_a_running_batch_ends_the_watcher_at_once(self):
        # Each case gives the line no hold: a unit that is no row of the batch, no
        # account file at all, an account file whose process is no jig batch, and a
        # batch file that does not parse.
        def no_batch():
            pass

        def other_process():
            sleeper = subprocess.Popen(["sleep", "600"])
            self.addCleanup(sleeper.wait)
            self.addCleanup(sleeper.kill)
            (self.batches / f"{PROJECT}-implementer").write_text(
                f"{sleeper.pid} rows.tsv\n", encoding="utf-8")

        cases = (("not a row", lambda: self.run_batch("u2")), ("no batch", no_batch),
                 ("not a batch", other_process),
                 ("bad batch file", lambda: self.run_batch(text="u1\tnot a prompt\n")))
        self.append("start s1")
        for case, setup in cases:
            with self.subTest(case=case):
                for path in self.batches.iterdir():
                    path.unlink()
                setup()
                self.append("report: u1 OK")
                self.assertEqual(self.finished(self.start()), ["report: u1 OK"])

    def test_a_batch_that_ends_with_no_line_ends_the_watcher_with_the_held_line(self):
        # The batch is killed and writes no end line: the next look at the held line
        # finds no running batch, so the line comes out on its own.
        batch = self.run_batch("u1")
        self.append("start s1")
        watcher = self.start()
        self.append("hourly update", "report: u1 OK")
        self.mark_is("2\n")
        self.assert_still_waiting(watcher)
        batch.kill()
        batch.wait()
        self.assertEqual(self.finished(watcher), ["report: u1 OK"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "3\n")

    def test_a_held_line_stays_after_the_mark_when_the_watcher_is_ended(self):
        # SIGTERM while a line is held prints nothing, and the mark stays before the
        # line, past the clock tick before it. The next run holds the line again and
        # prints it with the next line that it does not hold.
        self.run_batch("u1")
        self.append("start s1")
        watcher = self.start()
        self.append("hourly update", "report: u1 OK")
        self.mark_is("2\n")
        watcher.terminate()
        self.assertEqual(self.finished(watcher), [])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "2\n")
        again = self.start()
        self.assert_still_waiting(again)
        self.append("inbox: one")
        self.assertEqual(self.finished(again), ["report: u1 OK", "inbox: one"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "4\n")

    def test_held_lines_come_before_the_output_of_a_wait_that_ends(self):
        # A wait that the watcher runs ends with the timeout code while a line is held:
        # the held line comes first, then the output of the wait, and the mark moves
        # past the held line. The clock tick before the held line moves the mark when
        # the watcher has read the line, which tells the test that it holds it. u2 runs,
        # so its lock is there and its wait starts at once.
        self.run_batch("u1", "u2")
        self.lock("u2")
        self.append("start s1")
        watcher = self.start("u2")
        self.child_pid("u2")
        self.append("hourly update", "report: u1 OK")
        self.mark_is("2\n")
        self.assert_still_waiting(watcher)
        (self.home / "wait-exit-u2").write_text("4\n", encoding="utf-8")
        self.assertEqual(self.finished(watcher),
                         ["report: u1 OK", "jig wait: watching u2",
                          "u2 runs past three times its expected minutes",
                          "jig wait u2 exit 4: u2 runs past three times its "
                          "expected minutes"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "3\n")

    def test_a_held_line_has_no_time_limit_and_outlives_a_freed_account(self):
        # The OK report of u1 is held through ten checks of held lines, and the batch
        # then frees the account a by removing its file while it runs on in b: the
        # report stays held, because only a line that is not held, the end of the
        # batch or the end of a wait lets it out. The usage text names no time limit
        # of the kind that held lines once had.
        self.run_batch("u1", "u2", "u3")
        self.append("start s1")
        watcher = self.start()
        self.append("hourly update", "report: u1 OK")
        self.mark_is("2\n")
        time.sleep(10 * 1.0 + QUIET)
        self.assertIsNone(watcher.poll(), "the watcher ended")
        self.account_file("a").unlink()
        time.sleep(2 * 1.0 + QUIET)
        self.assertIsNone(watcher.poll(), "the watcher ended")
        self.append("inbox: one")
        self.assertEqual(self.finished(watcher), ["report: u1 OK", "inbox: one"])
        usage = run([ORCH, PROJECT, "events", "--next", "not an ID"], env=self.env())
        self.assertEqual(usage.returncode, 2)
        self.assertIn("Held lines have no time limit", usage.stderr)
        for word in ("JIG_HOLD_MINUTES", "events.held", "minutes (30"):
            self.assertNotIn(word, usage.stderr)

    def lock(self, unit, minutes_ago=0):
        """Write a lock that names a running session of the unit, whose start is that
        many minutes ago; a lock with another start is another run of the unit."""
        started = datetime.datetime.now().astimezone() - datetime.timedelta(
            minutes=minutes_ago)
        (self.locks / f"{PROJECT}-acct-{unit}").write_text(
            f"session={PROJECT}-impl-{unit}\nstart={started.isoformat(timespec='seconds')}\n",
            encoding="utf-8")

    def origin(self, *subjects):
        """Push an empty commit for each subject, oldest first, to the fixture origin of
        -dev, which the conf file names through the orchestrator's clone; the first call
        makes both."""
        clone = self.tmp / "dev-clone"
        env = self.env()
        if not clone.exists():
            bare = self.tmp / "dev-origin.git"
            git_ok(env, "init", "-q", "--bare", "-b", "0.1", bare)
            git_ok(env, "clone", "-q", bare, clone)
            conf = self.home / ".config" / "jig" / f"{PROJECT}.conf"
            conf.parent.mkdir(parents=True, exist_ok=True)
            conf.write_text(f"REPO={clone}\nBRANCH=0.1\n", encoding="utf-8")
        for subject in subjects:
            git_ok(env, "-C", clone, "commit", "-q", "--allow-empty", "-m", subject)
        git_ok(env, "-C", clone, "push", "-q", "origin", "HEAD:0.1")

    def wait_started(self, unit):
        return (self.home / f"wait-args-{unit}").exists()

    def test_a_row_that_has_not_started_gets_its_wait_when_its_lock_comes(self):
        # u2 is a row of the running batch with no lock: no wait in 3 checks, and the
        # run goes on. Its lock then starts the wait with the minutes given, and the end
        # of that wait with exit 6 ends the run with its output and its line.
        self.run_batch("u1", "u2", "u3")
        self.append("start s1")
        watcher = self.start("u2:40")
        time.sleep(3 * 1.0 + QUIET)
        self.assertFalse(self.wait_started("u2"))
        self.assertIsNone(watcher.poll(), "the watcher ended")
        self.lock("u2")
        self.until(lambda: self.wait_started("u2"), "the wait of u2")
        self.assertEqual((self.home / "wait-args-u2").read_text(encoding="utf-8"),
                         f"{PROJECT} u2 --expected 40\n")
        self.child_pid("u2")
        (self.home / "wait-exit-u2").write_text("6\n", encoding="utf-8")
        self.assertEqual(self.finished(watcher),
                         ["jig wait: watching u2",
                          "u2 runs past three times its expected minutes",
                          "jig wait u2 exit 6: u2 runs past three times its expected "
                          "minutes"])

    def test_a_lock_of_a_reported_start_waits_for_the_lock_of_a_new_start(self):
        # The lock of u1 belongs to a start whose report is on origin, a worker that
        # the batch has not closed yet: no wait. The lock of the next start, with
        # another start time, starts it. The clone's remote-tracking ref is set one
        # commit back, and the watcher's fetch must leave it there: jig batch's commands
        # fetch into that ref in the same clone.
        self.run_batch("u1", "u2", "u3")
        self.origin("status: u1 start", "log: u1")
        clone, env = self.tmp / "dev-clone", self.env()
        git_ok(env, "-C", clone, "update-ref", "refs/remotes/origin/0.1", "HEAD~1")
        before = git_ok(env, "-C", clone, "rev-parse", "refs/remotes/origin/0.1")
        self.lock("u1", minutes_ago=5)
        self.append("start s1")
        watcher = self.start("u1")
        time.sleep(3 * 1.0 + QUIET)
        self.assertFalse(self.wait_started("u1"))
        self.lock("u1")
        self.until(lambda: self.wait_started("u1"), "the wait of u1")
        self.assertIsNone(watcher.poll(), "the watcher ended")
        self.assertEqual(git_ok(env, "-C", clone, "rev-parse", "refs/remotes/origin/0.1"),
                         before)

    # The second half of this test can fail on a correct watcher. SIGSTOP can land
    # after the watcher found the batch still running and before it read the event
    # file, so after SIGCONT the end line alone ends it, as when a real batch writes
    # its end line before it exits. The skip stays until the test makes the watcher
    # stop between two looks.
    @unittest.skip("races with the watcher: SIGSTOP can land in the middle of a look")
    def test_a_batch_that_ends_before_the_row_starts_ends_the_watcher(self):
        # u2 waits for its start while the report of u1 is held. The batch is killed
        # with no line: the run prints the held line, then the line of u2, and the
        # mark is past the held line. When the end line of the batch is there in the
        # same look, it comes before the line of u2.
        ended = "events --next: u2: the batch ended before this row started"
        batch = self.run_batch("u1", "u2", "u3")
        self.append("start s1")
        watcher = self.start("u2")
        self.append("hourly update", "report: u1 OK")
        self.mark_is("2\n")
        self.assert_still_waiting(watcher)
        batch.kill()
        batch.wait()
        self.assertEqual(self.finished(watcher), ["report: u1 OK", ended])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "3\n")
        self.assertFalse(self.wait_started("u2"))
        batch = self.run_batch("u1", "u2", "u3")
        watcher = self.start("u2")
        self.assert_still_waiting(watcher)
        # The watcher is stopped while the batch ends and its line comes, so that its
        # next look finds both.
        watcher.send_signal(signal.SIGSTOP)
        batch.kill()
        batch.wait()
        self.append("batch: rows.tsv ended: 0")
        watcher.send_signal(signal.SIGCONT)
        self.assertEqual(self.finished(watcher), ["batch: rows.tsv ended: 0", ended])

    def test_an_id_that_is_no_row_gets_its_wait_at_once(self):
        # u9 is no row of the batch and has no lock: its wait starts at once, and its
        # refusal ends the run with its output and its line.
        self.run_batch("u1", "u2", "u3")
        self.append("start s1")
        watcher = self.start("u9")
        self.until(lambda: self.wait_started("u9"), "the wait of u9")
        self.child_pid("u9")
        (self.home / "wait-exit-u9").write_text("1\n", encoding="utf-8")
        lines = self.finished(watcher)
        self.assertEqual(lines[-1], "jig wait u9 exit 1: u9 runs past three times its "
                                    "expected minutes")

    def test_a_stopped_report_of_an_earlier_start_is_held(self):
        # u1 runs a new start, its lock is there, and the newest commit of u1 on origin
        # is the status of that start: the STOPPED report is of the start before, and
        # comes out with the next line that is not held. With the newest log of u1
        # last, the report is of the current start and ends the run at once.
        self.run_batch("u1", "u2", "u3")
        self.origin("status: u1 start", "log: u1", "status: u1 start")
        self.lock("u1")
        self.append("start s1")
        watcher = self.start("u1")
        self.append("hourly update", "report: u1 STOPPED: context")
        self.mark_is("2\n")
        self.assert_still_waiting(watcher)
        self.append("report: u2 NEEDS SPEC: IQ-1")
        self.assertEqual(self.finished(watcher), ["report: u1 STOPPED: context",
                                                  "report: u2 NEEDS SPEC: IQ-1"])
        self.origin("log: u1")
        self.append("report: u1 STOPPED: context")
        self.assertEqual(self.finished(self.start("u1")), ["report: u1 STOPPED: context"])

    def test_a_stopped_report_with_no_lock_is_held_until_the_batch_ends(self):
        # With no lock of u1 the report stays held, through 3 checks; a lock of a new
        # start, with the status of that start newest on origin, keeps it held 3 more;
        # the end of the batch with no line then ends the run with it.
        batch = self.run_batch("u1", "u2", "u3")
        self.origin("status: u1 start", "log: u1")
        self.append("start s1")
        watcher = self.start("u1")
        self.append("hourly update", "report: u1 STOPPED: context")
        self.mark_is("2\n")
        time.sleep(3 * 1.0 + QUIET)
        self.assertIsNone(watcher.poll(), "the watcher ended")
        self.origin("status: u1 start")
        self.lock("u1")
        time.sleep(3 * 1.0 + QUIET)
        self.assertIsNone(watcher.poll(), "the watcher ended")
        batch.kill()
        batch.wait()
        self.assertEqual(self.finished(watcher), ["report: u1 STOPPED: context"])

    def test_other_stopped_and_not_ok_reports_end_the_watcher_at_once(self):
        # A STOPPED report of a unit that is not given ends the run at once, and so
        # does NEEDS SPEC of a unit given with no lock. So does a report of a unit whose
        # wait ended at its report in this run: NEEDS SPEC, and STOPPED too, with the
        # status of a new start newest on origin.
        self.run_batch("u1", "u2", "u3")
        self.origin("status: u1 start", "log: u1", "status: u1 start")
        self.lock("u1")
        self.append("start s1", "report: u1 STOPPED: context")
        self.assertEqual(self.finished(self.start()), ["report: u1 STOPPED: context"])
        (self.locks / f"{PROJECT}-acct-u1").unlink()
        self.append("report: u1 NEEDS SPEC: IQ-1")
        self.assertEqual(self.finished(self.start("u1")), ["report: u1 NEEDS SPEC: IQ-1"])
        for line in ("report: u1 NEEDS SPEC: IQ-1", "report: u1 STOPPED: context"):
            with self.subTest(line=line):
                self.lock("u1")
                (self.home / "wait-exit-u1").unlink(missing_ok=True)
                (self.home / "wait-pid-u1").unlink(missing_ok=True)
                watcher = self.start("u1")
                pid = self.child_pid("u1")
                (self.home / "wait-exit-u1").write_text("0\n", encoding="utf-8")
                self.child_gone(pid)
                self.append(line)
                self.assertEqual(self.finished(watcher), [line])

    def test_a_sent_ctx_line_of_a_row_is_held(self):
        # A soft and a hard line that reached u1 are held, and come out with the next
        # line that is not held, or when the batch ends with no line.
        soft = "ctx: u1 400000 tokens, at or above 400000: soft line sent"
        hard = "ctx: u1 430000 tokens, at or above 430000: hard line sent"
        batch = self.run_batch("u1", "u2", "u3")
        self.append("start s1")
        watcher = self.start()
        self.append("hourly update", soft)
        self.mark_is("2\n")
        self.assert_still_waiting(watcher)
        self.append(hard)
        self.assert_still_waiting(watcher)
        self.append("report: u2 NEEDS SPEC: IQ-1")
        self.assertEqual(self.finished(watcher), [soft, hard, "report: u2 NEEDS SPEC: IQ-1"])
        watcher = self.start()
        self.append(soft)
        self.assert_still_waiting(watcher)
        batch.kill()
        batch.wait()
        self.assertEqual(self.finished(watcher), [soft])

    def test_a_ctx_line_not_sent_or_of_no_row_ends_the_watcher_at_once(self):
        # A line not sent needs the orchestrator, and so does a ctx line of u9, which is
        # no row, and one of u1 with no running batch.
        lines = ["ctx: u1 400000 tokens, at or above 400000: soft line not sent: the "
                 "session is gone", "ctx: u9 400000 tokens, at or above 400000: soft line "
                 "sent"]
        batch = self.run_batch("u1", "u2", "u3")
        self.append("start s1")
        for line in lines:
            with self.subTest(line=line):
                self.append(line)
                self.assertEqual(self.finished(self.start()), [line])
        batch.kill()
        batch.wait()
        line = "ctx: u1 400000 tokens, at or above 400000: soft line sent"
        self.append(line)
        self.assertEqual(self.finished(self.start()), [line])

    def test_the_idle_line_of_an_account_ends_the_watcher_with_the_held_lines(self):
        # The report of u1 is held; the idle line of the account b then ends the run at
        # once, both lines come out in the order of the file, and the mark is after
        # both. The same holds when the batch has freed a, the account of u1, and only
        # the file of b is left.
        idle = (f"idle: b: no unit since 23:49; start the next step, or write why you "
                f"wait in ~/ws/reviews/{PROJECT}/orch/waiting")
        self.run_batch("u1", "u2", "u3")
        self.append("start s1")
        for case in ("both account files", "a freed"):
            with self.subTest(case=case):
                if case == "a freed":
                    self.account_file("a").unlink()
                    idle = idle.replace("idle: b:", "idle: a:")
                watcher = self.start()
                self.append("hourly update", "report: u1 OK")
                before = len(self.path.read_text(encoding="utf-8").splitlines())
                self.mark_is(f"{before - 1}\n")
                self.assert_still_waiting(watcher)
                self.append(idle)
                self.assertEqual(self.finished(watcher), ["report: u1 OK", idle])
                self.assertEqual(self.mark.read_text(encoding="utf-8"), f"{before + 1}\n")

    def test_the_ok_report_of_a_unit_given_ends_the_watcher_although_it_is_a_row(self):
        # u2 is a row of the running batch, and its wait ends at the report, as jig wait
        # does: the OK report of u2 still ends the watcher at once, with the mark after
        # it, because the session named u2 to be woken by it. With two units given, the
        # OK report of u3, a row with no start yet, ends it as well, also with a note.
        self.run_batch("u1", "u2", "u3")
        self.lock("u2")
        (self.home / "wait-exit-u2").write_text("0\n", encoding="utf-8")
        self.append("start s1")
        watcher = self.start("u2")
        self.child_gone(self.child_pid("u2"))
        self.assert_still_waiting(watcher)
        self.append("report: u2 OK")
        self.assertEqual(self.finished(watcher), ["report: u2 OK"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "2\n")
        watcher = self.start("u2:40", "u3")
        self.append("report: u3 OK: one test skipped")
        self.assertEqual(self.finished(watcher), ["report: u3 OK: one test skipped"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "3\n")

    def test_a_unit_given_leaves_other_ok_reports_and_its_ctx_line_held(self):
        # With u2 given, the OK report of u1 and a sent ctx line of u2 need no step and
        # stay held; the OK report of u2 then ends the watcher with both before it, in
        # the order of the file. With no unit given, the OK report of u2 is held as the
        # report of any row, and comes out with the next line that is not held.
        soft = "ctx: u2 400000 tokens, at or above 400000: soft line sent"
        self.run_batch("u1", "u2", "u3")
        self.lock("u2")
        self.append("start s1")
        watcher = self.start("u2")
        self.child_pid("u2")
        self.append("hourly update", "report: u1 OK")
        self.mark_is("2\n")
        self.assert_still_waiting(watcher)
        self.append(soft)
        self.assert_still_waiting(watcher)
        self.append("report: u2 OK")
        self.assertEqual(self.finished(watcher), ["report: u1 OK", soft, "report: u2 OK"])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "5\n")
        watcher = self.start()
        self.append("report: u2 OK")
        self.assert_still_waiting(watcher)
        self.append("inbox: one")
        self.assertEqual(self.finished(watcher), ["report: u2 OK", "inbox: one"])


class TestWatcherOfAnEndedSession(OrchTestCase):
    def test_watcher_ends_when_the_session_that_started_it_ends(self):
        # A fixture session in tmux starts the watcher as a background process in a
        # process group of its own, with its output on a pipe, as a harness tool does.
        # When the tmux session is killed, the watcher ends too, within a few seconds.
        (self.reviews / "orch").mkdir()
        self.event_file().write_text("start s1\n", encoding="utf-8")
        pid_file = self.tmp / "watcher.pid"
        runner = (f"import subprocess; "
                  f"w = subprocess.Popen([{str(ORCH)!r}, {PROJECT!r}, 'events'], "
                  f"stdout=subprocess.PIPE, start_new_session=True); "
                  f"open({str(pid_file)!r}, 'w').write(str(w.pid)); "
                  f"[print(line) for line in w.stdout]")
        self.tmux("new-session", "-d", "-s", "fixture", sys.executable, "-c", runner)
        self.until(lambda: self.read(pid_file), what="the watcher")
        pid = int(self.read(pid_file))
        # Once the session is gone, nothing else would end a watcher that this test
        # leaves when it fails, and the watcher would follow a deleted file for good.
        self.addCleanup(end_watcher, pid)
        self.assertTrue(running(pid))
        # The watcher notes its parent only once it has loaded and started to follow
        # the file; a session killed before that, on a slow host, leaves no change of
        # parent to see. A line that it prints shows that it follows.
        with open(self.event_file(), "a", encoding="utf-8") as stream:
            stream.write("inbox: ready\n")
        self.until(lambda: "inbox: ready" in self.screen("fixture"), what="the first line")
        self.tmux("kill-session", "-t", "=fixture")
        self.until(lambda: not running(pid), what="the end of the watcher")


def end_watcher(pid):
    """End the watcher with this pid if it still runs.

    Its command line is read first, so that a later process that got the same pid is
    left alone.
    """
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as stream:
            arguments = stream.read().split(b"\0")
    except OSError:
        return
    if b"events" in arguments and PROJECT.encode() in arguments:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def running(pid):
    """Say whether a process runs; one that has ended but is not yet reaped does not."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stream:
            return stream.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


# A timestamp as date -Iseconds prints it, which starts every line the loop writes.
STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d"
# The pattern that counts idle lines in the update log, as a person would count them.
IDLE_PATTERN = "^[0-9T:+-]* idle: "
CHANGED = "hourly: something changed"
IDLE = "hourly: nothing changed"


def load_orch():
    """Load the supervisor script as a module, for the tests of its plain functions."""
    return load_tool(ORCH)


class HourlyChecks:
    """Helpers for the tests of the hourly tick, which runs every second here."""

    hourly = "1"

    def updates(self):
        return self.clone / "impl" / "orch" / "updates.log"

    def idle_count(self):
        counted = run(["grep", "-c", IDLE_PATTERN, self.updates()])
        return int(counted.stdout.strip() or 0)

    def hourly_lines(self):
        """Return each line of the event file that holds the words "hourly update"."""
        return [line for line in self.events() if "hourly update" in line]

    def ticks(self):
        """Return the log's record of each tick, oldest first."""
        return [line for line in self.log().splitlines() if " hourly: " in line]

    def stop_loop(self):
        self.assertEqual(self.orch("stop").returncode, 0, self.log())


class TestHourly(HourlyChecks, OrchTestCase):
    def test_quiet_ticks_write_idle_lines_and_append_no_event(self):
        # No event comes and origin cannot be fetched, so nothing changes. Each of three
        # ticks appends an idle line that names the orchestrator and the start of the
        # loop; the event file never gets "hourly update"; every line in the
        # update log and in the loop's log starts with a timestamp.
        before = time.time()
        self.start()
        self.until(lambda: self.idle_count() >= 3, what="three idle lines")
        self.stop_loop()
        self.assertEqual(self.hourly_lines(), [])
        lines = self.read(self.updates()).splitlines()
        self.assertEqual(len(lines), self.idle_count())
        self.assertEqual(len(lines), len([tick for tick in self.ticks() if IDLE in tick]))
        since = set()
        for line in lines:
            match = re.fullmatch(rf"({STAMP}) idle: waits for the orchestrator since ({STAMP})",
                                 line)
            self.assertTrue(match, line)
            since.add(match[2])
        self.assertEqual(len(since), 1, lines)
        started = datetime.datetime.fromisoformat(since.pop()).timestamp()
        self.assertGreaterEqual(started, int(before))
        self.assertLessEqual(started, time.time())
        for line in self.log().splitlines():
            self.assertRegex(line, rf"^{STAMP} ")

    def test_inbox_line_before_a_tick_gives_no_idle_line_and_no_hourly_update(self):
        # An inbox line goes into the event file between two ticks. The next tick
        # writes no idle line and appends no event; the ticks after it, with nothing
        # new, write idle lines again, since the time of that inbox line. The event file
        # holds the inbox line and never a line with "hourly update".
        self.start()
        path = self.srv / "in" / PROJECT / "note.md"
        path.write_text("hello\n", encoding="utf-8")
        self.until(lambda: any(CHANGED in tick for tick in self.ticks()),
                   what="the tick after the inbox line")
        self.until(lambda: IDLE in self.ticks()[-1], what="a quiet tick after it")
        self.stop_loop()
        self.assertEqual(self.hourly_lines(), [])
        self.assertIn(self.inbox_line(path), self.events())
        log = self.log().splitlines()
        delivered = next(index for index, line in enumerate(log)
                         if f"appended: {self.inbox_line(path)}" in line)
        after = [line for line in log[delivered:] if " hourly: " in line]
        self.assertIn(CHANGED, after[0])
        self.assertEqual(len([tick for tick in self.ticks() if CHANGED in tick]), 1)
        self.assertEqual(self.idle_count(), len([tick for tick in self.ticks() if IDLE in tick]))
        # The idle line gives the time of the inbox line, which the log also stamps.
        since = self.read(self.updates()).splitlines()[-1].rsplit(" since ", 1)[1]
        stamped = log[delivered].split()[0]
        self.assertLessEqual(abs(datetime.datetime.fromisoformat(since).timestamp()
                                 - datetime.datetime.fromisoformat(stamped).timestamp()), 1)

    def test_waited_for_reads_the_newest_line_of_the_status_log(self):
        # A start line as the newest line names that unit; an end line, a log with no
        # lines, or a line of another form names the orchestrator.
        waited_for = load_orch().waited_for
        start = "2026-11-09T12:00:00-08:00 a1 start started 48e7773\n"
        end = "2026-11-09T13:00:00-08:00 a1 end OK 6360901\n"
        self.assertEqual(waited_for(start), "unit a1")
        self.assertEqual(waited_for(start + end), "the orchestrator")
        self.assertEqual(waited_for(start + end + start), "unit a1")
        self.assertEqual(waited_for(start + "\n\n"), "unit a1")
        self.assertEqual(waited_for(""), "the orchestrator")
        self.assertEqual(waited_for(None), "the orchestrator")
        self.assertEqual(waited_for("a1 start\n"), "the orchestrator")
        self.assertEqual(waited_for("2026-11-09T12:00:00-08:00 Bad/ID start started x\n"),
                         "the orchestrator")


class TestHourlyOrigin(HourlyChecks, ReportTestCase):
    def wait_for_fetch(self, commit=None):
        self.until(lambda: self.watched() == commit if commit else self.watched(),
                   what="the loop's fetch")

    def test_pushed_commit_that_changes_only_the_update_log_is_no_change(self):
        # The orchestrator pushes its update log alone. Once the loop has fetched it,
        # two more ticks pass, and both write idle lines and append no event.
        self.start()
        self.wait_for_fetch()
        path = self.writer / "impl" / "orch" / "updates.log"
        path.write_text("2026-11-09T09:00:00-08:00 the first hourly update\n",
                        encoding="utf-8")
        commit = self.push("orch: hourly update")
        self.wait_for_fetch(commit)
        seen = len(self.ticks())
        self.until(lambda: len(self.ticks()) >= seen + 2, what="two ticks after the fetch")
        self.assertEqual([tick for tick in self.ticks() if CHANGED in tick], [])
        self.assertEqual(self.hourly_lines(), [])

    def test_pushed_commit_that_changes_another_file_is_a_change(self):
        # A commit that changes a spec reaches origin after the first fetch: the next
        # tick finds the change, so it writes no idle line, and the event file never
        # gets a line with "hourly update".
        self.start()
        self.wait_for_fetch()
        path = self.writer / "specs" / "spec.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("a new rule\n", encoding="utf-8")
        self.push("spec: a new rule")
        self.until(lambda: any(CHANGED in tick for tick in self.ticks()),
                   what="the tick that finds the change")
        self.stop_loop()
        self.assertEqual(self.hourly_lines(), [])

    def test_idle_line_names_the_unit_that_runs(self):
        # On origin, the newest line of the status log starts unit a1, so a quiet tick
        # says that the project waits for that unit.
        path = self.writer / "impl" / "log" / "status.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("2026-11-09T10:00:00-08:00 z9 start started abc\n"
                        "2026-11-09T11:00:00-08:00 z9 end OK def\n"
                        "2026-11-09T12:00:00-08:00 a1 start started def\n", encoding="utf-8")
        self.push("status: a1 start")
        self.start()
        self.until(lambda: " idle: waits for unit a1 since " in self.read(self.updates()),
                   what="an idle line that names a1")
        self.assertEqual(self.hourly_lines(), [])


class TestReminders(HourlyChecks, OrchTestCase):
    def state(self, due, later):
        """Write state.md with one login item due on the date due and a token due later."""
        (self.clone / "impl" / "orch" / "state.md").write_text(
            "# demo orchestrator state\n\n## Current\n\n"
            "- Heads: none, act by 2000-01-01 stands outside the Open part.\n\n"
            "## Open\n\n"
            "Each item ends with the date to act on it, as `act by 2000-01-01`.\n\n"
            "- The claude.ai login of orchestrator: expires 2099-01-01,\n"
            f"  act by {due}.\n"
            f"- The product push token: expires 2099-01-01, act by {later}.\n"
            "- Eric runs the block new. Act at once.\n\n"
            "## Next units\n\n1. The kickoff.\n", encoding="utf-8")

    def reminders(self):
        return [line for line in self.events() if line.startswith("reminder: ")]

    def two_more_ticks(self):
        seen = len(self.ticks())
        self.until(lambda: len(self.ticks()) >= seen + 2, what="two more ticks")

    def test_due_item_is_appended_once_across_ticks_and_restarts_and_again_for_a_new_date(self):
        # The login item is due today and the token item a week later. The login item
        # gets one line, joined from its two lines, and no other tick or a restart of the
        # loop appends it again; the token item gets none. When the login item gets a new
        # date, already past, the next tick appends it once more.
        today = datetime.date.today()
        later = today + datetime.timedelta(days=7)
        self.state(today, later)
        line = ("reminder: The claude.ai login of orchestrator: expires 2099-01-01, "
                f"act by {today}.")
        self.start()
        self.until(lambda: self.reminders(), what="the reminder")
        self.two_more_ticks()
        self.stop_loop()
        self.until(lambda: not self.alive(), what="the end of the session")
        self.start()
        self.two_more_ticks()
        self.assertEqual(self.reminders(), [line])
        recorded = (self.reviews / "orch" / "reminded").read_text(encoding="utf-8")
        self.assertEqual(recorded, f"{today} {line[len('reminder: '):]}\n")
        yesterday = today - datetime.timedelta(days=1)
        self.state(yesterday, later)
        self.until(lambda: len(self.reminders()) == 2, what="the reminder for the new date")
        self.two_more_ticks()
        self.stop_loop()
        self.assertEqual(self.reminders(), [line, line.replace(str(today), str(yesterday))])

    def test_due_items_reads_only_the_open_part_up_to_today(self):
        # Under Open: an item due yesterday over two lines, one due today written with a
        # capital A, one due tomorrow, one with no date and one with a date that does
        # not exist. Only the first two are due, each as one line; the dated line under
        # Current and the sentence between the heading and the list are not items.
        due_items = load_orch().due_items
        text = ("## Current\n\n- Heads: act by 2026-01-01.\n\n## Open\n\n"
                "Each item ends as `act by 2026-01-01`.\n\n"
                "- Token: expires 2026-03-08,\n  act by 2026-03-01.\n"
                "- Login: expires 2026-03-09, Act by 2026-03-02.\n"
                "* Login: expires 2026-03-10, act by 2026-03-03.\n"
                "- Block: act at once, no date.\n"
                "- Odd: act by 2026-02-30.\n\n## Next units\n\n- act by 2026-01-01\n")
        self.assertEqual(due_items(text, datetime.date(2026, 3, 2)), [
            ("Token: expires 2026-03-08, act by 2026-03-01.", "2026-03-01"),
            ("Login: expires 2026-03-09, Act by 2026-03-02.", "2026-03-02")])
        self.assertEqual(due_items(text, datetime.date(2026, 2, 28)), [])


def at_minute(minutes):
    """A fixed clock: minutes after 2026-03-02 10:00 local time."""
    start = datetime.datetime(2026, 3, 2, 10, 0).astimezone()
    return start + datetime.timedelta(minutes=minutes)


class TestLoopDown(OrchTestCase):
    """The loop of jig watches the loops of the other projects of the host.

    The loop of jig runs in process with a fixture conf file for jig and conf files of
    the other projects. The loop runs as the orchestrator account, so the activity
    files, the records of a deliberate stop and the logs of the other projects are all
    in the fixture home. One call of watch_loops is one activity poll, a minute apart
    on a fixed clock.
    """

    def setUp(self):
        super().setUp()
        self.orch = load_orch()
        conf_dir = self.home / ".config" / "jig"
        text = (conf_dir / f"{PROJECT}.conf").read_text(encoding="utf-8")
        (conf_dir / "jig.conf").write_text(text.replace(PROJECT, "jig"), encoding="utf-8")
        for name in ("alpha", "beta"):
            (conf_dir / f"{name}.conf").write_text(f"REPO=~/ws/src/{name}-dev\n",
                                                   encoding="utf-8")
        (self.home / "ws" / "reviews" / "jig" / "orch").mkdir(parents=True)
        self.minute = 0

    def orch_dir(self, project):
        path = self.home / "ws" / "reviews" / project / "orch"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def activity(self, project, state, written, since=0):
        """Write the activity file of a project as its loop writes it at that minute."""
        (self.orch_dir(project) / "activity").write_text(
            f"{state}\t{self.orch.stamp(at_minute(since))}\t"
            f"{self.orch.stamp(at_minute(written))}\n", encoding="utf-8")

    def stopped(self, project, present=True):
        path = self.orch_dir(project) / "stopped"
        if present:
            path.write_text("2026-03-02T10:00:00-08:00\n", encoding="utf-8")
        else:
            path.unlink(missing_ok=True)

    def loop(self, project="jig"):
        env = self.base_env()
        env.update(LOGNAME="orchestrator", USER="orchestrator")

        def getpwnam(name):
            raise KeyError(name)

        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("pwd.getpwnam", getpwnam):
            loop = self.orch.Orch(project)
        loop.downs = self.orch.LoopsDown(60.0)
        loop.queue, loop.problems = [], {}
        loop.state.mkdir(parents=True, exist_ok=True)
        return loop

    def poll(self, loop, minute=None):
        """Run one activity poll at the next minute, or at the given one; return the
        lines it queued."""
        self.minute = self.minute + 1 if minute is None else minute
        env = self.base_env()
        env.update(LOGNAME="orchestrator", USER="orchestrator")
        before = len(loop.queue)
        with mock.patch.dict(os.environ, env, clear=True):
            loop.watch_loops(at_minute(self.minute))
        return [line for line, _ in loop.queue[before:]]

    def test_down_loop_gives_one_line_and_a_new_one_after_it_ran_again(self):
        # The loop of alpha wrote down at minute 0 and left no record of a stop; its
        # log ends with the stop line and then the two lines of its last look for forks.
        # beta has a conf file and no activity file, so no loop of it ran here.
        self.activity("alpha", "down", 0)
        (self.orch_dir("alpha") / "supervisor.log").write_text(
            "2026-03-02T09:59:58-08:00 stopped: signal SIGTERM\n"
            "2026-03-02T10:00:00-08:00 looked for forks of 1234\n"
            "2026-03-02T10:00:00-08:00 looked again for forks of 1234\n", encoding="utf-8")
        loop = self.loop()
        self.assertEqual(self.poll(loop), ["loop-down: alpha since 10:00:00: "
                                           "2026-03-02T09:59:58-08:00 stopped: signal "
                                           "SIGTERM"])
        self.assertEqual(self.poll(loop), [])
        # alpha runs a unit for a poll, then is down again: a new stop, a new line.
        self.activity("alpha", "unit", 3, since=3)
        self.assertEqual(self.poll(loop, 3), [])
        self.activity("alpha", "down", 4, since=4)
        lines = self.poll(loop, 4)
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("loop-down: alpha since 10:04:00: "), lines)

    def test_activity_file_more_than_three_polls_old_gives_the_line(self):
        # alpha was busy at minute 0, and its loop wrote nothing more, as after a
        # SIGKILL. Three polls later the file is still fresh enough; at the fourth it
        # is down since its written time. Its log cannot be read.
        self.activity("alpha", "busy", 0)
        loop = self.loop()
        self.assertEqual(self.poll(loop, 3), [])
        self.assertEqual(self.poll(loop, 4), ["loop-down: alpha since 10:00:00: no log"])
        # On another day the date comes before the time.
        other_day = self.loop()
        self.assertEqual(self.poll(other_day, 24 * 60),
                         ["loop-down: alpha since 2026-03-02 10:00:00: no log"])

    def judged(self, loop, minute):
        """Run the look at the other loops of one activity poll at the given minute, as
        the loop runs it with its fixture wall clock; return the lines it queued."""
        self.minute = minute
        env = self.base_env()
        env.update(LOGNAME="orchestrator", USER="orchestrator")
        before = len(loop.queue)
        with mock.patch.dict(os.environ, env, clear=True):
            loop.judge_others(at_minute(minute))
        return [line for line, _ in loop.queue[before:]]

    def frozen_loop(self, stall_minutes=15):
        loop = self.loop()
        loop.freeze = self.orch.Freeze(60.0)
        loop.stalls = self.orch.Stalls(stall_minutes * 60, 60.0)
        return loop

    def test_polls_right_after_a_freeze_of_the_host_call_no_loop_down(self):
        # alpha was busy at minute 0, and the host froze after the poll of minute 1.
        # The poll of minute 5 comes 4 polls after the one before: it and the next 2
        # are quiet, though alpha's file is more than 3 polls old. Its loop never wrote
        # again, so the poll of minute 8 gives the line.
        self.activity("alpha", "busy", 0)
        loop = self.frozen_loop()
        self.assertEqual(self.judged(loop, 1), [])
        self.assertEqual([self.judged(loop, minute) for minute in (5, 6, 7)], [[]] * 3)
        self.assertEqual(self.judged(loop, 8), ["loop-down: alpha since 10:00:00: no log"])

    def test_a_gap_of_three_polls_or_less_skips_nothing(self):
        # The poll of minute 4 comes 3 polls after the one of minute 1: no freeze, so
        # the file of minute 0, 4 polls old, gives the line at once.
        self.activity("alpha", "busy", 0)
        loop = self.frozen_loop()
        self.assertEqual(self.judged(loop, 1), [])
        self.assertEqual(self.judged(loop, 4), ["loop-down: alpha since 10:00:00: no log"])

    def test_a_stall_due_at_a_freeze_gives_its_line_only_after_the_quiet_polls(self):
        # jig waits on alpha since minute 0, with a stall time of 5 minutes; alpha's
        # loop writes idle each minute. The stall falls due at the gap to minute 6, and
        # its line comes at minute 9, after the 3 quiet polls.
        loop = self.frozen_loop(stall_minutes=5)
        loop.waits_file.parent.mkdir(parents=True, exist_ok=True)
        loop.waits_file.write_text(f"alpha\t{self.orch.stamp(at_minute(0))}\tthe block\n",
                                   encoding="utf-8")
        lines = []
        for minute in (1, 6, 7, 8, 9):
            self.activity("alpha", "idle", minute)
            lines.append(self.judged(loop, minute))
        self.assertEqual(lines[:4], [[]] * 4)
        self.assertEqual(lines[4], ["stall: alpha idle since 10:00 (waits on: the block)"])

    def test_activity_file_that_does_not_parse_gives_the_time_it_was_first_found_so(self):
        # At minute 1 the file holds no activity line and alpha has the record of a
        # stop: no line. At minute 2 the record is gone: the line names minute 1, when
        # the loop of jig first found the file so.
        (self.orch_dir("alpha") / "activity").write_text("half a line", encoding="utf-8")
        self.stopped("alpha")
        loop = self.loop()
        self.assertEqual(self.poll(loop, 1), [])
        self.stopped("alpha", present=False)
        self.assertEqual(self.poll(loop, 2), ["loop-down: alpha since 10:01:00: no log"])

    def test_record_of_a_deliberate_stop_and_a_missing_activity_file_give_no_line(self):
        self.activity("alpha", "down", 0)
        self.stopped("alpha")
        loop = self.loop()
        self.assertEqual([self.poll(loop) for _ in range(5)], [[]] * 5)

    def test_loop_that_starts_between_the_two_reads_of_one_poll_gives_no_line(self):
        # alpha's loop was stopped on purpose and starts again just as the loop of jig
        # polls: after the first of the two reads of alpha's files, it writes idle and
        # then removes the record. Read in the other order, the old down and the
        # missing record would give a false line.
        self.activity("alpha", "down", 0)
        self.stopped("alpha")
        real_activity, real_lexists = self.orch.read_activity, os.path.lexists
        started = []

        def start_after(result):
            if not started:
                started.append(True)
                self.activity("alpha", "idle", self.minute, since=self.minute)
                self.stopped("alpha", present=False)
            return result

        def read_activity(path):
            found = real_activity(path)
            return start_after(found) if path.parent.parent.name == "alpha" else found

        def lexists(path):
            found = real_lexists(path)
            return start_after(found) if pathlib.Path(path).parent.parent.name == "alpha" \
                else found

        loop = self.loop()
        with mock.patch.object(self.orch, "read_activity", read_activity), \
                mock.patch("os.path.lexists", lexists):
            self.assertEqual(self.poll(loop), [])
        self.assertEqual(started, [True])

    def test_only_the_loop_of_jig_watches_and_never_itself(self):
        # jig's own activity file says down; alpha is down too. The loop of jig tells
        # of alpha only, and the loop of another project tells of nothing.
        self.activity("jig", "down", 0)
        self.activity("alpha", "down", 0)
        self.assertEqual(self.poll(self.loop()), ["loop-down: alpha since 10:00:00: no log"])
        self.assertEqual(self.poll(self.loop(PROJECT)), [])


# A process in place of Claude Code that notes a SIGTERM in the file of its first
# argument and then exits.
class TestWakeLine(OrchTestCase):
    """The loop types the wake line into its own session when the session is deaf.

    The loop runs in process. Each call of poll() is one activity poll a minute after
    the last, with the screen that the poll read. The process test is a fixture flag,
    tmux is a fake that answers the pane mode and gives the styled screens of the box
    check, and the typing is a fake that records each line.
    """

    def setUp(self):
        super().setUp()
        self.module = load_orch()
        with mock.patch.dict(os.environ, self.base_env(), clear=True):
            self.loop = self.module.Orch(PROJECT)
        self.loop.state.mkdir(parents=True, exist_ok=True)
        self.loop.problems, self.loop.deaf = {}, self.module.Deaf()
        self.loop.fetch_worked = True
        self.loop.box_sleep = lambda seconds: None
        self.watcher = False
        self.loop.watcher_runs = lambda pane: self.watcher
        # The styled screens of the box check: those in boxes first, one a reading,
        # then box for good.
        self.box, self.boxes = drawn_screen(""), []
        self.mode, self.failure, self.typed = "0", None, []
        self.minute = 0

    def fake_tmux(self, *args):
        if args[0] == "display-message":
            return subprocess.CompletedProcess(args, 0, f"{self.mode}\n", "")
        if args[0] == "capture-pane" and "-e" in args:
            screen = self.boxes.pop(0) if self.boxes else self.box
            return subprocess.CompletedProcess(args, 0, screen, "")
        raise AssertionError(f"unexpected tmux call {args}")

    def deliver(self, session, text):
        if self.failure is None:
            self.typed.append((self.minute, text))
        return self.failure

    def poll(self, screen=None, kind="live"):
        """Run the watcher part of one activity poll; return the lines it typed."""
        self.minute += 1
        before = len(self.typed)
        shown = jig_tmux.plain(drawn_screen("")) if screen is None else screen
        with mock.patch.object(self.module.jig_tmux, "tmux", self.fake_tmux), \
                mock.patch.object(self.module.jig_tmux, "deliver", self.deliver):
            self.loop.watch_watcher(self.module.Reading(kind), shown, at_minute(self.minute))
        return [text for _, text in self.typed[before:]]

    def wake_line(self, since):
        return (f"jig: no event watcher runs since {since}. Act on the last lines it "
                f"printed, then start it again: jig orch {PROJECT} events --next")

    def record(self):
        return (self.loop.state / "watcher").read_text(encoding="utf-8")

    def log(self):
        return (self.loop.state / "supervisor.log").read_text(encoding="utf-8")

    def test_idle_screen_with_no_watcher_types_one_line_at_the_third_poll(self):
        # The session waits at an empty box with no watcher from the first poll on. The
        # first line comes at the third poll, with the time of the first, and is logged;
        # the next poll types nothing.
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.record(), f"none since {self.module.stamp(at_minute(1))} 0\n")
        self.assertEqual(self.poll(), [])
        line = self.wake_line("10:01")
        self.assertEqual(self.poll(), [line])
        self.assertIn(f" nudge: {line}\n", self.log())
        self.assertTrue(self.record().endswith(" 1\n"), self.record())
        self.assertEqual(self.poll(), [])

    def test_watcher_at_the_second_poll_sets_the_count_to_zero(self):
        # A watcher at the second poll ends the deaf period. The next period starts at
        # the third poll, so its line comes at the fifth.
        self.poll()
        self.watcher = True
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.record(), "runs\n")
        self.watcher = False
        self.assertEqual([self.poll(), self.poll()], [[], []])
        self.assertEqual(self.poll(), [self.wake_line("10:03")])

    def test_dialog_and_running_turn_and_no_reading_type_nothing(self):
        # A screen with a dialog, one with a running turn and a poll with no reading
        # each set the count to 0, so three deaf polls never come in a row; the period
        # stays open over them.
        running = jig_tmux.plain(drawn_screen("", above=SPINNER))
        for screen in (DIALOG_SCREEN, running):
            self.assertEqual([self.poll(), self.poll(), self.poll(screen)], [[], [], []])
        self.assertEqual([self.poll(), self.poll(), self.poll(kind=None)], [[], [], []])
        self.assertEqual(self.record().split()[:2], ["none", "since"])
        self.assertEqual(self.typed, [])

    def test_copy_mode_typed_text_and_a_changed_box_type_nothing(self):
        # The line is due at the third poll, but the pane is in copy mode; then the box
        # holds typed text; then the box changes from a placeholder to an empty box
        # within the 10 seconds. Each poll types nothing, and the line goes at the first
        # poll with a quiet box.
        self.poll(), self.poll()
        self.mode = "1"
        self.assertEqual(self.poll(), [])
        self.mode, self.box = "0", drawn_screen("draft")
        self.assertEqual(self.poll(), [])
        self.box, self.boxes = drawn_screen(""), [drawn_screen(PLACEHOLDER)]
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.poll(), [self.wake_line("10:01")])

    def test_box_with_only_text_of_the_harness_types_the_line(self):
        # A placeholder and a suggested prompt are no typed text.
        self.box = drawn_screen(PLACEHOLDER)
        self.poll(), self.poll()
        self.assertEqual(len(self.poll()), 1)
        self.box = drawn_screen(SUGGESTION)
        self.poll(), self.poll()
        self.assertEqual(len(self.poll()), 1)

    def test_failed_fetch_types_nothing(self):
        # While the last fetch from origin failed, the due line waits; it goes at the
        # first poll after a fetch that worked.
        self.loop.fetch_worked = False
        self.assertEqual([self.poll() for _ in range(5)], [[]] * 5)
        self.loop.fetch_worked = True
        self.assertEqual(len(self.poll()), 1)

    def test_next_lines_come_3_15_60_and_360_polls_after_the_line_before(self):
        # A session that stays deaf gets its lines at polls 3, 6, 21, 81, 441 and 801.
        for _ in range(801):
            self.poll()
        self.assertEqual([minute for minute, _ in self.typed], [3, 6, 21, 81, 441, 801])
        self.assertTrue(self.record().endswith(" 6\n"), self.record())

    def test_failed_typing_is_logged_and_the_line_is_due_at_the_next_poll(self):
        self.poll(), self.poll()
        self.failure = "the text did not reach the input box"
        self.assertEqual(self.poll(), [])
        self.assertIn(" nudge: not sent: the text did not reach the input box\n", self.log())
        self.failure = None
        self.assertEqual(len(self.poll()), 1)

    def test_status_prints_the_watcher_line(self):
        # No file, then each form of the file, then a file more than 3 activity polls
        # old.
        def watcher():
            lines = self.orch("status").stdout.splitlines()
            return [line for line in lines if " watcher: " in line]

        self.assertEqual(watcher(), [f"jig orch: {PROJECT}: watcher: unknown"])
        path = self.loop.state / "watcher"
        path.write_text("runs\n", encoding="utf-8")
        self.assertEqual(watcher(), [f"jig orch: {PROJECT}: watcher: runs"])
        since = datetime.datetime.now().astimezone().replace(second=0, microsecond=0)
        path.write_text(f"none since {since.isoformat()} 2\n", encoding="utf-8")
        self.assertEqual(watcher(), [f"jig orch: {PROJECT}: watcher: none since "
                                     f"{since.strftime('%H:%M')}, 2 wake lines"])
        old = time.time() - 4 * 60
        os.utime(path, (old, old))
        self.assertEqual(watcher(), [f"jig orch: {PROJECT}: watcher: unknown"])


SIGNAL_NOTER = ("import pathlib, signal, sys, time\n"
                "def ended(number, frame):\n"
                "    pathlib.Path(sys.argv[1]).write_text('SIGTERM\\n')\n"
                "    sys.exit(0)\n"
                "signal.signal(signal.SIGTERM, ended)\n"
                "time.sleep(120)\n")


class TestRolloverThroughAWrapper(OrchTestCase):
    """jig orch rollover when the pane's process is a shell that runs Claude Code as its
    child, as the shell of sg does for a member of the session group."""

    def test_claude_below_the_wrapper_gets_the_signal_and_the_wrapper_does_not(self):
        # The test holds the loop's lock in place of a loop. The wrapper notes a SIGTERM
        # of its own in another file; it waits for its child, so it would note one only
        # after the child ended. The child is signalled, the wrapper is not.
        state = self.reviews / "orch"
        state.mkdir()
        descriptor = os.open(state / "loop.lock", os.O_RDWR | os.O_CREAT)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(descriptor, b"1\n")
        self.addCleanup(os.close, descriptor)
        claude_id = str(uuid.uuid4())
        claude_noted, wrapper_noted = self.tmp / "claude-signal", self.tmp / "wrapper-signal"
        child = subprocess.list2cmdline([sys.executable, "-c", SIGNAL_NOTER,
                                         str(claude_noted), "--session-id", claude_id])
        wrapper = f"trap 'echo SIGTERM > {wrapper_noted}' TERM; {child}; sleep 1"
        result = self.tmux("new-session", "-d", "-s", SESSION, "-x", "80", "-y", "20",
                           "exec sh -c " + shlex.quote(wrapper))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.tmux("set-option", "-t", f"={SESSION}", "remain-on-exit", "on")
        shown = self.tmux("display-message", "-p", "-t", f"={SESSION}:",
                          "#{session_id}\t#{socket_path}\t#{pane_id}").stdout.strip()
        tmux_id, socket, pane_id = shown.split("\t")
        (state / "session-ids").write_text(f"{tmux_id} {claude_id}\n", encoding="utf-8")
        orch = load_orch()
        wrapper_pid = self.pane()["pid"]
        self.until(lambda: orch.session_process(wrapper_pid, claude_id)
                   not in (None, wrapper_pid), what="the process below the wrapper")
        claude_pid = orch.session_process(wrapper_pid, claude_id)
        env = self.base_env()
        env.update(TMUX=f"{socket},1,0", TMUX_PANE=pane_id)
        result = run([ORCH, PROJECT, "rollover"], env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"ending Claude Code session {claude_id}, pid {claude_pid}, in ",
                      result.stdout)
        self.until(claude_noted.exists, what="the signal of the process below the wrapper")
        self.until(lambda: (self.pane() or {"dead": True})["dead"],
                   what="the end of the wrapper")
        self.assertFalse(wrapper_noted.exists())


# The same, but one that also outlives the hangup of its terminal, so that only its own
# signal ends it, and not the end of a wrapper above it.
HANGUP_PROOF_NOTER = SIGNAL_NOTER.replace(
    "time.sleep(120)\n", "signal.signal(signal.SIGHUP, signal.SIG_IGN)\ntime.sleep(120)\n")


class TestStopThroughAWrapper(OrchTestCase):
    """jig orch stop when the pane's process is a shell that runs Claude Code as its
    child, as the shell of sg does for a member of the session group."""

    def test_claude_below_the_wrapper_has_ended_when_stop_returns(self):
        # No loop runs, so stop itself ends Claude Code in the loop's own session. The
        # wrapper notes a SIGTERM of its own in another file; it waits for its child, so
        # a signal to it alone would leave the child running, and the child ignores the
        # hangup that the end of the wrapper gives. When stop returns, the child has had
        # the signal and has ended, the wrapper has had none, and the pane is dead.
        state = self.reviews / "orch"
        state.mkdir()
        claude_id = str(uuid.uuid4())
        claude_noted, wrapper_noted = self.tmp / "claude-signal", self.tmp / "wrapper-signal"
        child = subprocess.list2cmdline([sys.executable, "-c", HANGUP_PROOF_NOTER,
                                         str(claude_noted), "--session-id", claude_id])
        wrapper = f"trap 'echo SIGTERM > {wrapper_noted}' TERM; {child}; sleep 1"
        result = self.tmux("new-session", "-d", "-s", SESSION, "-x", "80", "-y", "20",
                           "exec sh -c " + shlex.quote(wrapper))
        self.assertEqual(result.returncode, 0, result.stderr)
        # A window option, as the loop sets it, so that the pane stays when it dies.
        self.tmux("set-option", "-w", "-t", f"={SESSION}:", "remain-on-exit", "on")
        tmux_id = self.pane()["id"]
        (state / "session-ids").write_text(f"{tmux_id} {claude_id}\n", encoding="utf-8")
        orch = load_orch()
        wrapper_pid = self.pane()["pid"]
        self.until(lambda: orch.session_process(wrapper_pid, claude_id)
                   not in (None, wrapper_pid), what="the process below the wrapper")
        claude_pid = orch.session_process(wrapper_pid, claude_id)

        def end_child():
            # A stop that failed would leave the child running past the test.
            if orch.runs_session(claude_pid, claude_id):
                os.kill(claude_pid, signal.SIGKILL)

        self.addCleanup(end_child)
        result = self.orch("stop")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Claude Code has ended", result.stdout)
        self.assertFalse(orch.runs_session(claude_pid, claude_id),
                         "Claude Code below the wrapper still runs after the stop")
        self.assertTrue(claude_noted.exists())
        self.assertFalse(wrapper_noted.exists())
        self.assertTrue(self.pane()["dead"])


def later(seconds):
    """Return the time that many seconds from now, in the form that --until takes."""
    moment = datetime.datetime.now().astimezone() + datetime.timedelta(seconds=seconds)
    return moment.isoformat(timespec="seconds")


def clock(until):
    """Return a time of --until as the hold lines show it: HH:MM, with the date before
    it when it is not today."""
    moment = datetime.datetime.fromisoformat(until).astimezone()
    if moment.date() == datetime.date.today():
        return moment.strftime("%H:%M")
    return moment.strftime("%Y-%m-%d %H:%M")


class TestHoldEndPoint(ReportTestCase):
    """The loop carries out the end point of a hold that jig hold --until and jig unhold
    --until wrote, and jig orch status shows it.

    The hold folder and the root of the end point file are the test's own, and the loop
    reads the end point at an activity poll of one second.
    """

    def setUp(self):
        super().setUp()
        self.hold_dir = self.tmp / "hold"
        self.hold_dir.mkdir()
        self.hold = self.hold_dir / PROJECT
        self.end = self.srv / "hold" / f"{PROJECT}.until"

    def base_env(self):
        env = super().base_env()
        env.update(JIG_ORCH_ACTIVITY="1", JIG_HOLD_DIR=str(self.hold_dir))
        return env

    def tool(self, name, *args):
        result = run([ROOT / "libexec" / f"jig-{name}", PROJECT, *args], env=self.base_env())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def line(self):
        return self.read(self.hold).rstrip("\n")

    def came(self, text):
        self.until(lambda: f"hold: {PROJECT} {text}" in self.events(), what=f"the line {text}")

    def still_held(self):
        line = (f"hold: {PROJECT} still held: the hold file holds a hold that this end "
                f"point does not own")
        return self.events().count(line)

    def after_the_end_point(self):
        """Wait one second, so that a log commit comes later than the end point by its
        commit time, which git keeps in whole seconds."""
        time.sleep(1.1)

    def test_unhold_until_an_id_holds_again_at_its_report_ok_and_not_at_needs_spec(self):
        # The report NEEDS SPEC of u7 changes nothing; at its report OK the loop holds
        # with its own line and removes the end point. A hold until a time then takes
        # over that line, and at that time the loop removes the hold.
        self.hold.write_text("held 2026-12-01T10:00:00+00:00\n", encoding="utf-8")
        self.start()
        self.tool("unhold", "--until", "u7")
        self.assertFalse(self.hold.exists())
        self.assertTrue(self.end.exists())
        self.after_the_end_point()
        self.push_log("u7", "NEEDS SPEC: IQ-1")
        self.until(lambda: "report: u7 NEEDS SPEC" in self.events(), what="the report line")
        self.settle()
        self.assertFalse(self.hold.exists())
        self.assertTrue(self.end.exists())
        self.push_log("u7", "OK: done")
        self.came("held: u7 reported OK")
        self.assertRegex(self.line(), r"^held \S+ at the end point hold-at-ok u7$")
        self.assertFalse(self.end.exists())
        until = later(3)
        self.tool("hold", "--until", until)
        self.assertRegex(self.line(), r"^held \S+ until " + re.escape(until) + "$")
        self.came(f"unheld: the time {clock(until)} came")
        self.assertFalse(self.hold.exists())

    def test_hold_until_a_time_unholds_at_the_first_poll_after_that_time(self):
        self.start()
        until = later(3)
        self.tool("hold", "--until", until)
        self.assertRegex(self.line(), r"^held \S+ until " + re.escape(until) + "$")
        self.came(f"unheld: the time {clock(until)} came")
        self.assertGreaterEqual(datetime.datetime.now().astimezone(),
                                datetime.datetime.fromisoformat(until))
        self.assertFalse(self.hold.exists())
        self.assertFalse(self.end.exists())

    def test_a_hold_line_that_the_end_point_does_not_own_stays(self):
        # First the test writes another line over the owned one, then a plain hold comes
        # before the hold until a time: each time the hold stays, with the line still
        # held, and the end point is used up.
        self.start()
        self.tool("hold", "--until", later(3))
        self.hold.write_text("held by the weekly credit stop\n", encoding="utf-8")
        self.until(lambda: self.still_held() == 1, what="the line still held")
        self.assertEqual(self.line(), "held by the weekly credit stop")
        self.assertFalse(self.end.exists())
        self.tool("unhold")
        self.tool("hold")
        plain = self.line()
        self.tool("hold", "--until", later(3))
        self.assertEqual(self.line(), plain)
        self.until(lambda: self.still_held() == 2, what="the second line still held")
        self.assertEqual(self.line(), plain)
        self.assertFalse(self.end.exists())

    def test_unhold_until_a_time_holds_again_at_that_time(self):
        self.hold.write_text("held 2026-12-01T10:00:00+00:00\n", encoding="utf-8")
        self.start()
        until = later(3)
        self.tool("unhold", "--until", until)
        self.assertFalse(self.hold.exists())
        self.came(f"held: the time {clock(until)} came")
        self.assertRegex(self.line(),
                         r"^held \S+ at the end point hold-at " + re.escape(until) + "$")
        self.assertFalse(self.end.exists())

    def test_a_loop_that_starts_after_an_end_point_came_acts_at_its_first_poll(self):
        # Both end points came while no loop ran: the time of a hold until a time, and
        # then the report OK of an ID.
        until = later(2)
        self.tool("hold", "--until", until)
        self.until(lambda: datetime.datetime.now().astimezone()
                   > datetime.datetime.fromisoformat(until), what="the time")
        self.start()
        self.came(f"unheld: the time {clock(until)} came")
        self.assertFalse(self.hold.exists())
        self.orch("stop")
        self.until(lambda: not self.loop_runs(), what="the end of the loop")
        self.tool("unhold", "--until", "u7")
        self.after_the_end_point()
        self.push_log("u7", "OK: done")
        self.start()
        self.came("held: u7 reported OK")
        self.assertRegex(self.line(), r"^held \S+ at the end point hold-at-ok u7$")

    def test_after_a_reboot_the_loop_writes_the_owned_hold_line_again(self):
        # A reboot empties the hold folder, which the host makes again; the end point
        # file is on disk and stays, and its time has not come.
        self.tool("hold", "--until", later(600))
        owned = self.line()
        shutil.rmtree(self.hold_dir)
        self.hold_dir.mkdir()
        self.start()
        self.until(self.hold.exists, what="the hold file")
        self.assertEqual(self.line(), owned)
        self.assertTrue(self.end.exists())

    def test_an_end_point_file_that_does_not_parse_gets_one_log_line(self):
        self.end.parent.mkdir(parents=True)
        self.end.write_text("next sunday\n", encoding="utf-8")
        self.hold.write_text("held 2026-12-01T10:00:00+00:00\n", encoding="utf-8")
        self.start()
        self.until(lambda: "does not parse" in self.log(), what="the log line")
        time.sleep(QUIET)
        self.assertEqual(self.log().count("does not parse"), 1, self.log())
        self.assertEqual(self.line(), "held 2026-12-01T10:00:00+00:00")
        self.assertTrue(self.end.exists())
        self.assertEqual([line for line in self.events() if line.startswith("hold:")], [])

    def test_status_prints_each_form_of_the_hold_line(self):
        def shown():
            result = self.orch("status")
            prefix = f"jig orch: {PROJECT}: "
            lines = [line[len(prefix):] for line in result.stdout.splitlines()
                     if line.startswith(f"{prefix}hold: ")]
            self.assertEqual(len(lines), 1, result.stdout)
            self.assertIn(f"{prefix}waiting: ", result.stdout.split(lines[0])[0])
            return lines[0]

        self.assertEqual(shown(), "hold: not held")
        self.tool("hold")
        self.assertEqual(shown(), f"hold: held ({self.line()})")
        self.tool("unhold", "--until", "u7")
        self.assertEqual(shown(), "hold: not held until u7 reports OK, then held")
        soon = later(600)
        self.tool("unhold", "--until", soon)
        self.assertEqual(shown(), f"hold: not held until {clock(soon)}, then held")
        result = self.tool("hold", "--until", soon)
        self.assertEqual(shown(), f"hold: held ({self.line()}) until {clock(soon)}, then unheld")
        self.assertEqual(result.stdout.splitlines()[-1], shown())
        tomorrow = later(26 * 3600)
        self.tool("hold", "--until", tomorrow)
        self.assertEqual(shown(), f"hold: held ({self.line()}) until {tomorrow[:10]} "
                                  f"{tomorrow[11:16]}, then unheld")
