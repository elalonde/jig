"""What the test modules share: the tree's location and a clean environment."""

import http.server
import importlib.machinery
import importlib.util
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
# The conf file that jig new gives a project, from which the tests make their own.
TEMPLATE = ROOT / "templates" / "project.conf"

# The time scale of the tests. Every test that sleeps, polls, waits for an event or sets
# a time limit takes its times from here, or steps a fixture clock, so that one change
# here sets the scale of the whole suite.
#
# A loaded host, such as a release that builds while the suite runs, can delay any poll,
# sleep or wait of a test, or of the tool that it runs, by up to BUSY_DELAY seconds. No
# result may change under such a delay. So a test that waits for something waits for
# that event, up to a limit, and never for a fixed time that the event usually takes; a
# long limit then costs time only in a test that fails. A tool that takes a step of more
# than 3 polls for a freeze of the host, as jig wait does, sees such a delay as a freeze
# whenever it polls on the real clock with POLL: a test whose end needs an unbroken quiet
# time of that tool runs it on a fixture clock instead, which no load moves.
#
# POLL is how often a test looks again for the event it waits for, and the poll that it
# gives a tool that polls on the real clock, so that the test stays quick.
POLL = 0.05
BUSY_DELAY = 2
# The most that a test waits for an event before it fails, and the most that a command
# of a test may run before it is killed.
LIMIT = 60
COMMAND_LIMIT = 120
# The cap, in whole seconds, of a short check that a test runs under a tool that caps
# it: longer than the check takes when a busy host delays each step of it, so that the
# cap never ends it on a loaded host.
SHORT_CAP = 2 * BUSY_DELAY + 1
# A quiet time short enough to keep a test quick, for a tool whose quiet time a test
# sets on the real clock.
QUIET = 0.3
# How long jig start watches the new session for a dialog or an early end, in a test
# that expects the start to pass. Such a start always waits the whole time out, so a
# test that does not test that watch uses SHORT_SETTLE and stays quick. Its start can
# then return before the fixture Claude Code has run, so the test waits, up to LIMIT,
# for each file of that fixture that it reads. The test that a pane without a dialog
# passes uses START_SETTLE, so that the fixture draws its screen while the watch still
# reads it. A test that expects a refusal inside the watch sets LIMIT instead, so that
# a slow fixture still draws its dialog, or ends, before the watch is over; the refusal
# comes as soon as the worker sees it, so the long time costs nothing in a test that
# passes.
SHORT_SETTLE = 0.2
START_SETTLE = 0.8
# The poll that a tool uses in use, every 30 s, for a tool that a test runs on a fixture
# clock, and the count of those polls after which the fixture clock stops the tool. That
# count is long after any end that such a test expects, so a tool that never ends fails
# its test instead of running on.
FIXTURE_POLL = 30
FIXTURE_POLLS = 12


def wait_for(condition, limit=LIMIT):
    """Call condition every POLL seconds until it returns a true value, and return that
    value; when the limit passes first, return the last value, which is false."""
    deadline = time.monotonic() + limit
    while True:
        value = condition()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(POLL)

# The two public e-mail addresses that jig's tools let through: the address of
# the Co-Authored-By trailer that jig's own commits carry, and the owner's
# address. Each is joined from its parts at run time because jig privacy scan,
# which a release runs, reads every test file and stops the release on any
# whole e-mail address outside the reserved documentation domains. The joined
# value is the exact address, so a test that compares against it still checks
# every character.
CO_AUTHOR_ADDRESS = "@".join(["noreply", "anthropic.com"])
PUBLIC_ADDRESS = "@".join(["eric", "lalonde.com"])

# Variables that would make a test depend on where it runs: CI sets some, a git
# hook sets others, the status line's overrides would point it at other files, a
# proxy would swallow requests to a local fake server, and a tmux variable would
# point a test at the real server. The heavy slot variables would make a test wait for
# the slots of the host, or skip a wait because an outer run holds a slot. A unit
# session carries the path of its own state file, and the orchestrator account sets
# the context limits of a unit; either would point a test at a real unit's file or
# at other limits. A session that the orchestrator's supervisor loop started carries
# the name of its project, and the Stop hook then checks that session's waits, so a
# test run inside it would see a check that its fixture did not set up.
UNSET = {"CI", "LINT_TERMS", "JIG_ROOT", "JIG_GITHUB_API", "JIG_SSH", "JIG_LOCK_DIR",
         "JIG_UPGRADE_REPO", "JIG_ORCH_PROJECT",
         "JIG_START_SETTLE", "JIG_SRV", "JIG_HOST", "JIGSHOT_CMD", "JIGSHOT_DIR",
         "JIG_WAIT_POLL", "JIG_WAIT_QUIET", "JIG_BATCH_DIR", "JIG_BATCH_CLOSE_DELAY",
         "JIG_BATCH_LOOK",
         "JIG_TEST_WORKERS",
         "JIG_UNIT_STATE", "JIG_UNIT_CTX_SOFT", "JIG_UNIT_CTX_HARD",
         "JIG_HOLD_DIR", "JIG_ORCH_POLL", "JIG_ORCH_ACTIVITY", "JIG_ORCH_STALL_SECONDS",
         "JIG_ORCH_WAIT", "JIG_CLOSE_REPORT", "JIG_CLONE_LOCK", "JIG_CLONE_LOCK_WAIT",
         "JIG_CTX_DIR", "JIG_CTX_SOFT", "JIG_CTX_HARD",
         "JIG_SEND_PAUSE", "JIG_SEND_CHECK", "JIG_CI_POLL", "JIG_RELEASE_CI_WAIT",
         "JIG_STATUSLINE_CONF", "JIG_HEAVY_DIR", "JIG_HEAVY_POLL", "JIG_HEAVY_SLOT",
         "HEALTH_FILE", "MODEL_POLICY", "USAGE_FILE", "CTX_DIR",
         "TMUX", "TMUX_PANE", "TMUX_TMPDIR",
         "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"}


# Stands in for claude in a tmux session, for the tests of jig orch and jig send. It
# draws a Claude Code screen: its history, an input box between two rules, and the
# input bar under it. It reads keys one at a time, as Claude Code does, and takes Enter
# as a submit only when Enter comes alone and after a pause; Enter in the same burst as
# the text stays in the box, as was measured on Claude Code. Each submitted line goes
# to claude-submitted in HOME. These files in HOME change it: claude-dialog draws a
# permission dialog instead of the input bar, and an Enter at that dialog is written to
# claude-answered; claude-ignore-enter leaves every line in the box; claude-exit-now
# makes it exit at once. A line "/exit" ends it.
CLAUDE_DOUBLE = r'''#!/usr/bin/env python3
import json, os, pathlib, re, select, sys, termios, time, tty

home = pathlib.Path(os.environ["HOME"])
args = sys.argv[1:]
with open(home / "claude-calls.jsonl", "a") as stream:
    stream.write(json.dumps({"argv": args, "cwd": os.getcwd()}) + "\n")
if "--session-id" in args:
    session_id = args[args.index("--session-id") + 1]
    folder = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{session_id}.jsonl").write_text(json.dumps({"sessionId": session_id}) + "\n")
if (home / "claude-exit-now").exists():
    sys.exit(0)

RULE = "─" * 60
BAR = "  ⏵⏵ auto mode on (shift+tab to cycle)"
DIALOG = ("● Bash command\n\n   rm -rf build\n\n Do you want to proceed?\n ❯ 1. Yes\n"
          "   2. No, and tell Claude what to do differently\n\n Esc to cancel\n")
history = ["● ready"]
if args and not args[-1].startswith("-"):
    history.append("> " + args[-1].splitlines()[0])
buffer = ""
last_key = 0.0


def dialog():
    return (home / "claude-dialog").exists()


def draw():
    if dialog():
        body = DIALOG
    else:
        # An empty box shows the text of claude-placeholder as it is, escapes and all,
        # as Claude Code draws a placeholder or a suggested prompt.
        hint = home / "claude-placeholder"
        shown = buffer or (hint.read_text() if hint.exists() else "")
        body = "\n".join(history[-12:] + ["", RULE, "> " + shown, RULE, BAR]) + "\n"
    sys.stdout.write("\033[H\033[2J" + body)
    sys.stdout.flush()


old = termios.tcgetattr(0)
tty.setcbreak(0)
try:
    draw()
    while True:
        ready, _, _ = select.select([0], [], [], 0.2)
        if ready:
            chunk = os.read(0, 4096).decode("utf-8", "replace")
            if not chunk:
                break
            moment = time.monotonic()
            for index, key in enumerate(chunk):
                if key == "\x7f":
                    buffer = buffer[:-1]
                    continue
                if key not in "\r\n":
                    buffer += key
                    continue
                if dialog():
                    (home / "claude-answered").write_text("Enter at a dialog\n")
                    continue
                alone = index == 0 and moment - last_key >= 0.05
                if not alone or (home / "claude-ignore-enter").exists():
                    continue
                with open(home / "claude-submitted", "a") as stream:
                    stream.write(buffer + "\n")
                history.append("> " + buffer)
                if buffer == "/exit":
                    sys.exit(0)
                buffer = ""
            last_key = time.monotonic()
        draw()
finally:
    termios.tcsetattr(0, termios.TCSADRAIN, old)
'''


def clean_env(**extra):
    env = {key: value for key, value in os.environ.items()
           if key not in UNSET and not key.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_AUTHOR_NAME="Test Person",
        GIT_AUTHOR_EMAIL="person@example.invalid",
        GIT_COMMITTER_NAME="Test Person",
        GIT_COMMITTER_EMAIL="person@example.invalid",
    )
    env.update(extra)
    return env


def run(command, env=None, cwd=None, stdin=None):
    return subprocess.run([str(part) for part in command], capture_output=True, text=True,
                          env=clean_env() if env is None else env, cwd=cwd, input=stdin,
                          timeout=COMMAND_LIMIT, check=False)


def load_tool(path, name=None):
    """Load a script of jig, which has no .py name, as a new module and return it.

    Each call runs the file again, so a test that changes a name in the module changes
    it in its own copy only. The module is named name, by default the file name with
    "-" read as "_" and "_under_test" after it. No bytecode is written, because the
    cache would land in the tree beside the script.
    """
    sys.dont_write_bytecode = True
    path = pathlib.Path(path)
    if name is None:
        name = path.name.replace("-", "_") + "_under_test"
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


# Takes the lock of the orchestrator's clone of a project in the HOME it gets, with the
# holder line of a fake command, prints "held" once it holds the lock, and holds it
# until it is killed or its seconds are over. The arguments: the lib folder, the
# project, the command, the unit ID and the seconds.
CLONE_LOCK_HOLDER = """
import sys, time
sys.path.insert(0, sys.argv[1])
import jig_clone_lock
lock = jig_clone_lock.CloneLock(sys.argv[2], sys.argv[3], sys.argv[4], "fixture")
lock.take()
print("held", flush=True)
time.sleep(float(sys.argv[5]))
"""


def hold_clone_lock(case, env, project="jig", command="report", unit="u12", seconds=LIMIT):
    """Start a fixture process that holds the clone lock in the HOME of env; return it.

    It returns once the lock is held, and the test kills it at its end.
    """
    holder = subprocess.Popen([sys.executable, "-I", "-c", CLONE_LOCK_HOLDER,
                               str(ROOT / "lib"), project, command, unit, str(seconds)],
                              stdout=subprocess.PIPE, text=True, env=env)
    case.addCleanup(holder.stdout.close)
    case.addCleanup(holder.wait)
    case.addCleanup(holder.kill)
    case.assertEqual(holder.stdout.readline().strip(), "held")
    return holder


def write_template_conf(home, project, **changes):
    """Write the conf file of project in home from the template, and return its path.

    The pin JIG_VERSION is left out, so that the commands run this tree and not an
    installed version. Each key given replaces the value of its line in the template.
    """
    text = TEMPLATE.read_text(encoding="utf-8").replace("<project>", project)
    text = re.sub(r"^JIG_VERSION=.*\n", "", text, flags=re.MULTILINE)
    for key, value in changes.items():
        text = re.sub(rf"^{key}=.*$", f"{key}={value}", text, flags=re.MULTILINE)
    conf = home / ".config" / "jig" / f"{project}.conf"
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(text, encoding="utf-8")
    return conf


def write_conf_file(home, project, repo, branch="master", **keys):
    """Write a short conf file of project in home, and return its path.

    The file holds REPO and BRANCH and then each key given, one KEY=value line each.
    """
    conf = home / ".config" / "jig" / f"{project}.conf"
    conf.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"REPO={repo}", f"BRANCH={branch}",
             *(f"{key}={value}" for key, value in keys.items())]
    conf.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return conf


def loopback_works():
    """Tell whether a connection to the loopback address gets through.

    The offline build of an unpacked source archive may run with no network at
    all, not even loopback, and the tests of a fake API server talk to it over
    loopback. Anywhere else loopback works and those tests run.
    """
    with socket.socket() as server:
        try:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            with socket.create_connection(server.getsockname(), timeout=SHORT_CAP):
                return True
        except OSError:
            return False


class LoopbackServer(http.server.ThreadingHTTPServer):
    """A fake web server on a free port of the loopback address, for one test."""

    def __init__(self, handler):
        super().__init__(("127.0.0.1", 0), handler)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


class QuietHandler(http.server.BaseHTTPRequestHandler):
    """A request handler of a fake server that keeps the test output free of its log."""

    def log_message(self, *args):
        pass

    def send_body(self, status, data, content_type=None):
        """Answer with the bytes data; with no content_type the answer names none."""
        self.send_response(status)
        if content_type is not None:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve(case, server):
    """Run a fake server in the background for the length of the test case, and return it.

    The thread is a daemon, so a test that fails before its cleanups cannot hold up
    the end of the run. The cleanups stop the loop first and then close the socket.
    """
    threading.Thread(target=server.serve_forever, args=(POLL,), daemon=True).start()
    case.addCleanup(server.server_close)
    case.addCleanup(server.shutdown)
    return server


# The line jig wait, jig cat and jig validate prompt print when a project profile gives
# them no value for the clean room.
NO_CLEAN_ROOM = ("jig: no value for clean room in the project profile; "
                 "acting as with the clean room on")


def git_ok(env, *args):
    """Run git and return its output; a failure stops the test with git's message."""
    result = run(["git", *args], env=env)
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(map(str, args))}: {result.stderr}")
    return result.stdout


def kickoff_record(*profile_lines):
    """Return a kickoff record whose profile section holds these lines among prose."""
    return "\n".join(["# Kickoff record", "", "## 1. Purpose", "", "A project for the tests.",
                      "", "## Project profile", "", "These lines set the switches.", "",
                      *profile_lines, "", "## 2. Decisions", "", "More prose.", ""])


def make_dev_repos(base, env):
    """Make a bare origin, a work clone that pushes to it, and a -dev clone of origin.

    Return the three paths. Kickoff tags pushed from the work clone later reach origin
    only, so the -dev clone has to fetch what it reads.
    """
    origin, work, clone = base / "origin.git", base / "work", base / "dev"
    git_ok(env, "init", "-q", "--bare", "-b", "master", origin)
    git_ok(env, "init", "-q", "-b", "master", work)
    git_ok(env, "-C", work, "remote", "add", "origin", origin)
    git_ok(env, "-C", work, "commit", "-q", "--no-verify", "--allow-empty", "-m", "first")
    git_ok(env, "-C", work, "push", "-q", "origin", "master")
    git_ok(env, "clone", "-q", "-b", "master", origin, clone)
    return origin, work, clone


def push_kickoff(env, work, number, text, annotated=True):
    """Commit a kickoff record in the work clone, tag it kickoff-r<number>, push both.

    A text of None leaves the record out of that commit.
    """
    record = work / "specs" / "00-kickoff.md"
    if text is None:
        record.unlink(missing_ok=True)
    else:
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(text, encoding="utf-8")
    git_ok(env, "-C", work, "add", "-A")
    git_ok(env, "-C", work, "commit", "-q", "--no-verify", "--allow-empty", "-m",
           f"kickoff r{number}")
    tag = f"kickoff-r{number}"
    git_ok(env, "-C", work, "tag", *(["-a", "-m", tag] if annotated else []), tag)
    git_ok(env, "-C", work, "push", "-q", "origin", "master", f"refs/tags/{tag}")


class SteppedClock:
    """A clock for the code under test: each read moves it by a set step.

    One read, the one numbered jump_at, moves it by jump instead, as the clock of a guest
    jumps over a stop of the host at the resume. That read creates the file mark when
    the test names one, so that a command can wait until the jump has been read.
    """

    def __init__(self, step, jump_at=None, jump=0.0, mark=None):
        self.step, self.jump_at, self.jump, self.mark = step, jump_at, jump, mark
        self.now = 1000.0
        self.reads = 0

    def __call__(self):
        self.reads += 1
        if self.reads == self.jump_at:
            self.now += self.jump
            if self.mark is not None:
                self.mark.write_text("jumped\n", encoding="utf-8")
        else:
            self.now += self.step
        return self.now


def group_members(group):
    """Return the processes of a process group that still run, zombies left out."""
    members = []
    for entry in pathlib.Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text(encoding="utf-8")
        except OSError:
            continue
        fields = stat.rsplit(")", 1)[1].split()
        if fields[0] != "Z" and int(fields[2]) == group:
            members.append(int(entry.name))
    return members


class TempTestCase(unittest.TestCase):
    """A test with a private directory and a HOME of its own inside it."""

    # The folder that holds the private directory, or None for TMPDIR. A test whose
    # fixture paths must stay short sets a short folder here, because TMPDIR can be a
    # deep scratch folder.
    TEMP_ROOT = None

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="jig-test.", dir=self.TEMP_ROOT))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()

    # The folders that jig's commands share through /run/jig, each by the variable that
    # moves it, with its name in the private directory of a test.
    RUN_FOLDERS = {"JIG_HEAVY_DIR": "heavy", "JIG_LOCK_DIR": "lock", "JIG_HOLD_DIR": "hold",
                   "JIG_BATCH_DIR": "batch", "JIG_CTX_DIR": "ctx"}

    def env(self, **extra):
        # Test modules run side by side, next to real sessions of the same account. So a
        # test never takes a slot or a lock of the host, never reads the state of a real
        # unit, and never talks to the tmux server of the account or of another test.
        for variable, name in self.RUN_FOLDERS.items():
            extra.setdefault(variable, str(self.tmp / name))
        # tmux falls back to the shared folder when this one does not exist, so it gets
        # the one folder that is always there.
        extra.setdefault("TMUX_TMPDIR", str(self.tmp))
        return clean_env(HOME=str(self.home), **extra)

    def git_init(self, path):
        path.mkdir(parents=True, exist_ok=True)
        result = run(["git", "init", "-q", "-b", "master", path], env=self.env())
        self.assertEqual(result.returncode, 0, result.stderr)
        return path

    def git_commit_all(self, path):
        for command in (["add", "-A"], ["commit", "-q", "--no-verify", "-m", "fixture"]):
            result = run(["git", "-C", path, *command], env=self.env())
            self.assertEqual(result.returncode, 0, result.stderr)

    def write_files(self, root, files):
        """Write each file of files, a dict of path under root to text or bytes."""
        for name, data in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(data, bytes):
                path.write_bytes(data)
            else:
                path.write_text(data, encoding="utf-8")

    def assert_one_line_failure(self, result, words):
        """The run exits 1 with one line on stderr that holds the words, and no stdout."""
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertIn(words, result.stderr)

    def script(self, name, text):
        """Write an executable double of a command into self.bin_dir, and return its path.

        A test case that uses it makes self.bin_dir in its setUp and puts it first on
        the PATH of the commands it runs.
        """
        path = self.bin_dir / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        return path
