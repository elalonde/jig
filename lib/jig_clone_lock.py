"""The lock of the orchestrator's clone of a project's -dev repo.

jig start, jig report and jig close each fetch, commit and push in that clone, and
jig batch fetches there for its own looks at origin. Two batches of one project can run
at once, for example one in the implementer account and one in the spec writer's, and
then one command can find the commit of another in the clone before it is pushed and
refuse with "has 1 local commits; push them first". This lock lets one of them work in
the clone at a time.

The lock is a kernel lock (flock, exclusive) on ~/.cache/jig/<project>/clone.lock in
the orchestrator account, held while the command keeps the file open. So the end of the
command frees it, also at SIGKILL, and leaves no stale lock behind. While a command
holds it, the file holds one line "<command> <unit ID> <pid>", such as "report", the ID
of the unit and the pid of jig report, or "batch - <pid>" for jig batch. The line only
names the holder in the lines of a wait: the kernel lock alone says whether the lock
is held, and the line of a holder
that was killed stays until the next holder writes its own.

A command that finds the lock held waits for it, and after NOTE_AFTER_SECONDS prints
once on stderr who it waits for. After JIG_CLONE_LOCK_WAIT seconds, 300 when it is not
set, it stops waiting with Busy, which the command turns into its own refusal of a busy
clone, and changes nothing.

A command that holds the lock and runs another of these commands, as jig close runs
jig report for the report fill, passes the lock on: it sets JIG_CLONE_LOCK to
"<project> <pid>" for the child, with its own pid. A child that finds that value with
its own project and the pid of a process above it takes no lock and frees none, so it
does not wait for its own parent. Any other value is ignored.
"""

import contextlib
import fcntl
import os
import pathlib
import sys
import time

WAIT_ENV = "JIG_CLONE_LOCK_WAIT"
PASS_ENV = "JIG_CLONE_LOCK"
WAIT_SECONDS = 300
NOTE_AFTER_SECONDS = 5
# How often a waiting command tries the lock again; short, so that it takes the lock
# about as soon as the holder frees it.
POLL_SECONDS = 0.05
# The process table that the check of a passed-on lock reads; tests point it elsewhere.
PROC = pathlib.Path("/proc")
UNKNOWN = "?"


class Busy(Exception):
    """The lock stayed held for the whole wait, or the wait has a bad setting."""


def lock_path(project):
    return pathlib.Path(os.path.expanduser(f"~/.cache/jig/{project}/clone.lock"))


def wait_seconds():
    """Return the time of a wait: JIG_CLONE_LOCK_WAIT, which tests set, or 300."""
    text = os.environ.get(WAIT_ENV)
    if not text:
        return WAIT_SECONDS
    try:
        value = float(text)
    except ValueError:
        value = 0.0
    if value <= 0:
        raise Busy(f"setting: {WAIT_ENV} must be a positive number of seconds, not {text}")
    return value


def parent_of(pid):
    """Return the parent pid of a process, or 0 when the process table does not show it."""
    try:
        text = (PROC / str(pid) / "status").read_text(encoding="utf-8")
    except OSError:
        return 0
    for line in text.splitlines():
        if line.startswith("PPid:"):
            value = line.split(":", 1)[1].strip()
            return int(value) if value.isdigit() else 0
    return 0


def ancestors():
    """Return the pids above this process, its parent first.

    The walk stops below pid 1: init is above every process and never holds the lock,
    so a value with pid 1 would let any command skip the lock.
    """
    found = []
    pid = os.getppid()
    while pid > 1 and pid not in found:
        found.append(pid)
        pid = parent_of(pid)
    return found


def passed_on(project):
    """Say whether a process above this one holds the lock of the project for it."""
    words = os.environ.get(PASS_ENV, "").split()
    if len(words) != 2 or words[0] != project or not words[1].isdigit():
        return False
    return int(words[1]) in ancestors()


def holder_words(text):
    """Return the command, unit ID and pid of a holder's line, with ? for each one missing."""
    words = text.split()
    return [*words[:3], *[UNKNOWN] * (3 - len(words[:3]))]


class CloneLock:
    """The lock of one project's orchestrator clone, for one command of jig.

    take and free may nest in one process: only the outermost pair takes and frees the
    kernel lock. A second open file of the same lock in one process would wait for the
    first for ever, since flock counts each open file on its own.
    """

    def __init__(self, project, command, unit, clone, err=None):
        self.project = project
        self.command = command
        self.unit = unit or "-"
        self.clone = clone
        self.err = err or sys.stderr
        self.path = lock_path(project)
        self.depth = 0
        self.fd = None
        self.inherited = False

    def name(self):
        return f"jig {self.command} {self.unit} (pid {os.getpid()})"

    def holder(self):
        """Name the holder from the line in the file, as the lines of a wait show it."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            text = ""
        command, unit, pid = holder_words(text)
        return f"jig {command} {unit} (pid {pid})"

    def take(self):
        """Take the lock, waiting for its holder; raise Busy when the wait runs out."""
        if self.depth:
            self.depth += 1
            return
        if passed_on(self.project):
            self.inherited = True
            self.depth = 1
            return
        limit = wait_seconds()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
        except OSError as error:
            raise Busy(f"cannot open the lock {self.path}: {error.strerror}") from error
        began = time.monotonic()
        noted = False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                pass
            except OSError as error:
                os.close(fd)
                raise Busy(f"cannot lock {self.path}: {error.strerror}") from error
            waited = time.monotonic() - began
            if waited >= limit:
                holder = self.holder()
                os.close(fd)
                raise Busy(f"the -dev clone {self.clone} is held by {holder}; "
                           f"waited {round(waited)} s")
            if not noted and waited >= NOTE_AFTER_SECONDS:
                print(f"{self.name()} waits for {self.holder()}, which holds the lock of "
                      f"the -dev clone {self.clone}", file=self.err, flush=True)
                noted = True
            time.sleep(min(POLL_SECONDS, max(limit - waited, 0.001)))
        self.fd = fd
        self.depth = 1
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"{self.command} {self.unit} {os.getpid()}\n".encode("utf-8"), 0)

    def free(self):
        """Free the lock at the end of the outermost take; a passed-on lock stays held."""
        if not self.depth:
            return
        self.depth -= 1
        if self.depth:
            return
        if self.inherited:
            self.inherited = False
            return
        fd, self.fd = self.fd, None
        # Emptied before the unlock: after it, the next holder may already have written.
        try:
            os.ftruncate(fd, 0)
        except OSError:
            pass
        os.close(fd)

    def child_env(self, env=None):
        """Return the environment of a jig command that runs while this lock is held."""
        env = dict(os.environ if env is None else env)
        if self.depth:
            env[PASS_ENV] = (os.environ.get(PASS_ENV) if self.inherited
                             else f"{self.project} {os.getpid()}")
        return env


@contextlib.contextmanager
def held(lock, refuse):
    """Hold the lock for the block; at Busy, call refuse with the line of the refusal.

    refuse must raise: the block does not run without the lock.
    """
    try:
        lock.take()
    except Busy as error:
        refuse(str(error))
        raise
    try:
        yield lock
    finally:
        lock.free()
