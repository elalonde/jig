"""jig ctx: the context reading of a tmux session, and its exit code against the limits.

The context files live in a directory of the test's own, named by JIG_CTX_DIR. Every
tmux the tests run talks to a private server: the plain tests point TMUX_TMPDIR into
the test's directory, and the rollover test uses the supervisor tests' own server.
"""

import datetime
import json
import os
import pathlib
import shutil
import time

from tests.support import CLAUDE_DOUBLE, LIMIT, POLL, QUIET, ROOT, TempTestCase, run, wait_for
from tests.test_jig_orch import OrchTestCase
from tests.test_jig_orch import SESSION as ORCH_SESSION

TOOL = ROOT / "libexec" / "jig-ctx"
SESSION = "ctx-demo"
WINDOW = 1000000


def stamp(moment):
    return moment.isoformat(timespec="seconds")


def context_file(directory, session, tokens, written, modified=None):
    """Write a context file as the status line does, with written in whole seconds.

    modified, when given, becomes the file's modification time, so that a test can say
    to a fraction of a second when the figure was written.
    """
    data = {"session": session, "total_input_tokens": tokens, "context_window_size": WINDOW,
            "used_percentage": round(100 * tokens / WINDOW, 1), "written": stamp(written)}
    # Written aside and renamed into place, as the status line does, so that a reader
    # polling for the file never sees half of it.
    part = directory / f".{session}.part"
    part.write_text(json.dumps(data) + "\n", encoding="utf-8")
    if modified is not None:
        os.utime(part, (modified.timestamp(), modified.timestamp()))
    part.rename(directory / f"{session}.json")


class JigCtxTest(TempTestCase):
    def setUp(self):
        super().setUp()
        self.ctx_dir = self.tmp / "ctx"
        self.ctx_dir.mkdir()
        self.tmux_dir = self.tmp / "tmux"
        self.tmux_dir.mkdir()
        self.addCleanup(lambda: run(["tmux", "kill-server"], env=self.base_env()))

    def base_env(self, **extra):
        env = self.env(JIG_CTX_DIR=str(self.ctx_dir), TMUX_TMPDIR=str(self.tmux_dir))
        env.update(extra)
        return env

    def write(self, tokens, age=datetime.timedelta(seconds=5), session=SESSION):
        now = datetime.datetime.now().astimezone()
        context_file(self.ctx_dir, session, tokens, now - age)

    def ctx(self, *args, **extra):
        return run([TOOL, *args], env=self.base_env(**extra))

    def assert_reads(self, result, text, code):
        self.assertEqual((result.stdout, result.returncode), (text + "\n", code), result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_below_the_soft_limit_prints_the_reading_and_exits_0(self):
        # One token under the default soft limit of 400000, with no limit setting in the
        # environment: the session goes on.
        self.write(399999)
        self.assert_reads(self.ctx(SESSION), f"399999/{WINDOW}", 0)

    def test_at_the_soft_limit_exits_3(self):
        # 400000 tokens is the default soft limit itself: the session starts no new step.
        self.write(400000)
        result = self.ctx(SESSION)
        self.assert_reads(result, f"400000/{WINDOW}", 3)
        self.assertIn("soft limit of 400000", result.stderr)

    def test_just_under_the_hard_limit_still_exits_3(self):
        self.write(429999)
        self.assert_reads(self.ctx(SESSION), f"429999/{WINDOW}", 3)

    def test_at_the_hard_limit_exits_4(self):
        # 430000 tokens is the default hard limit: the session stops.
        self.write(430000)
        result = self.ctx(SESSION)
        self.assert_reads(result, f"430000/{WINDOW}", 4)
        self.assertIn("hard limit of 430000", result.stderr)

    def test_usage_text_gives_the_default_limits(self):
        # The help names both default limits, so a reader of it learns the numbers that
        # the exit codes stand for. It names none of the lower limits of earlier
        # releases, neither as a default nor as a setting of the orchestrator account,
        # because an orchestrator that reads such a number may set it back.
        result = self.ctx("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("400000 tokens", result.stdout)
        self.assertIn("430000 tokens", result.stdout)
        for old in ("200000 tokens", "230000", "150000", "180000", "250000", "280000",
                    "JIG_CTX_SOFT=", "JIG_CTX_HARD="):
            self.assertNotIn(old, result.stdout)

    def test_an_override_below_the_default_holds(self):
        # JIG_CTX_SOFT=200000 with no base and no hard setting: 199999 tokens goes on and
        # 200000 starts no new step, so a lower soft limit still replaces the default.
        self.write(199999)
        self.assert_reads(self.ctx(SESSION, JIG_CTX_SOFT="200000"), f"199999/{WINDOW}", 0)
        self.write(200000)
        result = self.ctx(SESSION, JIG_CTX_SOFT="200000")
        self.assert_reads(result, f"200000/{WINDOW}", 3)
        self.assertIn("soft limit of 200000 tokens: start", result.stderr)

    def test_limits_from_the_environment_replace_the_defaults(self):
        # With a soft limit of 100 and a hard one of 200, 150 tokens is between them.
        self.write(150)
        self.assert_reads(self.ctx(SESSION, JIG_CTX_SOFT="100", JIG_CTX_HARD="200"),
                          f"150/{WINDOW}", 3)
        self.assert_reads(self.ctx(SESSION, JIG_CTX_SOFT="100", JIG_CTX_HARD="150"),
                          f"150/{WINDOW}", 4)

    def test_a_limit_that_is_not_a_number_is_a_usage_error(self):
        self.write(150)
        result = self.ctx(SESSION, JIG_CTX_SOFT="250k")
        self.assertEqual((result.stdout, result.returncode), ("", 2))
        self.assertIn("JIG_CTX_SOFT", result.stderr)

    def in_dev_clone(self, base=None):
        """Make a fixture -dev clone of the project demo, with CTX_BASE in its conf file."""
        dev = self.tmp / "demo-dev"
        (dev / "impl" / "orch").mkdir(parents=True)
        config = self.home / ".config" / "jig"
        config.mkdir(parents=True)
        lines = ["REPO=~/ws/src/demo-dev", "BRANCH=0.1"]
        if base is not None:
            lines.append(f"CTX_BASE={base}")
        (config / "demo.conf").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return dev

    def orch_ctx(self, cwd):
        """Run jig ctx in cwd with overrides of 150000 and 180000 for its two limits.

        Overrides below the defaults show that the base goes on top of a set limit too,
        and not only on top of a default.
        """
        return run([TOOL, SESSION], cwd=cwd,
                   env=self.base_env(JIG_CTX_SOFT="150000", JIG_CTX_HARD="180000"))

    def test_the_harness_base_goes_on_top_of_the_default_limits(self):
        # CTX_BASE=30000 and no limit setting, as in the orchestrator account: the soft
        # limit is 430000 and the hard one 460000, and each line names the sum and the
        # base.
        dev = self.in_dev_clone(30000)
        self.write(429999)
        self.assert_reads(run([TOOL, SESSION], cwd=dev, env=self.base_env()),
                          f"429999/{WINDOW}", 0)
        self.write(430000)
        result = run([TOOL, SESSION], cwd=dev, env=self.base_env())
        self.assert_reads(result, f"430000/{WINDOW}", 3)
        self.assertEqual(result.stderr, "jig ctx: at or above the soft limit of 430000 "
                                        "tokens (base 30000 + 400000): start no new step\n")
        self.write(460000)
        result = run([TOOL, SESSION], cwd=dev, env=self.base_env())
        self.assert_reads(result, f"460000/{WINDOW}", 4)
        self.assertEqual(result.stderr, "jig ctx: at or above the hard limit of 460000 "
                                        "tokens (base 30000 + 430000): exit after the "
                                        "current tool call\n")

    def test_the_harness_base_of_the_project_is_added_to_both_limits(self):
        # CTX_BASE=30000 with limits of 150000 and 180000: the soft limit is 180000 and
        # the hard one 210000, each line names the sum and the base, and the readout on
        # stdout stays as it was. A subfolder of the -dev clone finds the project too.
        dev = self.in_dev_clone(30000)
        self.write(179999)
        self.assert_reads(self.orch_ctx(dev), f"179999/{WINDOW}", 0)
        self.write(180000)
        result = self.orch_ctx(dev)
        self.assert_reads(result, f"180000/{WINDOW}", 3)
        self.assertEqual(result.stderr, "jig ctx: at or above the soft limit of 180000 "
                                        "tokens (base 30000 + 150000): start no new step\n")
        self.write(210000)
        result = self.orch_ctx(dev / "impl" / "orch")
        self.assert_reads(result, f"210000/{WINDOW}", 4)
        self.assertEqual(result.stderr, "jig ctx: at or above the hard limit of 210000 "
                                        "tokens (base 30000 + 180000): exit after the "
                                        "current tool call\n")

    def test_with_no_key_the_limits_have_no_base(self):
        # The conf file of the project has no CTX_BASE: 150000 tokens is the soft limit
        # itself, and the line is the one without a base.
        dev = self.in_dev_clone()
        self.write(150000)
        result = self.orch_ctx(dev)
        self.assert_reads(result, f"150000/{WINDOW}", 3)
        self.assertIn("soft limit of 150000 tokens: start", result.stderr)

    def test_outside_a_dev_clone_the_base_of_the_conf_file_is_not_read(self):
        # The conf file has a base, but jig ctx runs in a folder of no -dev clone, so it
        # knows no project and uses the base 0.
        self.in_dev_clone(30000)
        self.write(150000)
        self.assert_reads(self.orch_ctx(self.tmp), f"150000/{WINDOW}", 3)

    def test_a_bad_base_is_named_and_the_base_0_decides(self):
        # A base that is no whole number, and one above 100000: jig ctx says on stderr
        # that it uses the base 0, and 150000 tokens then exits 3.
        for bad in ("abc", "100001"):
            with self.subTest(base=bad):
                shutil.rmtree(self.tmp / "demo-dev", ignore_errors=True)
                shutil.rmtree(self.home / ".config", ignore_errors=True)
                dev = self.in_dev_clone(bad)
                self.write(150000)
                result = self.orch_ctx(dev)
                self.assert_reads(result, f"150000/{WINDOW}", 3)
                lines = result.stderr.splitlines()
                self.assertIn(f"CTX_BASE '{bad}'", lines[0])
                self.assertIn("using the base 0", lines[0])
                self.assertIn("soft limit of 150000 tokens: start", lines[1])

    def test_a_base_of_100000_is_still_used(self):
        # 100000 is the largest base that counts: with it, 150000 tokens is below the
        # soft limit of 250000.
        dev = self.in_dev_clone(100000)
        self.write(150000)
        result = self.orch_ctx(dev)
        self.assert_reads(result, f"150000/{WINDOW}", 0)
        self.assertEqual(result.stderr, "")

    def test_usage_text_names_the_harness_base(self):
        result = self.ctx("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("CTX_BASE", result.stdout)

    def test_a_missing_file_prints_none_and_exits_2(self):
        self.assert_reads(self.ctx(SESSION), "none (no file)", 2)

    def test_a_file_older_than_3_minutes_prints_none_with_its_age(self):
        self.write(1000, age=datetime.timedelta(seconds=200))
        result = self.ctx(SESSION)
        self.assertEqual(result.returncode, 2, result.stderr)
        # The age counts on while the tool starts, so allow a few seconds over 200.
        self.assertRegex(result.stdout, r"\Anone \(20[0-9] s old\)\n\Z")

    def test_a_file_just_under_3_minutes_old_still_counts(self):
        self.write(1000, age=datetime.timedelta(seconds=170))
        self.assert_reads(self.ctx(SESSION), f"1000/{WINDOW}", 0)

    def test_a_file_with_a_bad_shape_prints_none_without_a_traceback(self):
        for text in ("{not json", json.dumps({"session": SESSION}), "[]"):
            with self.subTest(text=text):
                (self.ctx_dir / f"{SESSION}.json").write_text(text, encoding="utf-8")
                self.assert_reads(self.ctx(SESSION), "none (bad file)", 2)

    def test_a_session_name_that_leaves_the_directory_is_refused(self):
        result = self.ctx("../ctx/x")
        self.assertEqual((result.stdout, result.returncode), ("", 2))
        self.assertIn("bad tmux session name", result.stderr)

    def test_outside_tmux_with_no_argument_is_a_usage_error(self):
        self.write(1000)
        result = self.ctx()
        self.assertEqual((result.stdout, result.returncode), ("", 2))
        self.assertIn("not inside tmux", result.stderr)

    def test_help_gives_the_exit_codes(self):
        result = self.ctx("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in ("usage: jig ctx [-h] [session]", "  3  at or above the soft limit",
                     "  4  at or above the hard limit", "  2  no reading (none)"):
            self.assertIn(line, result.stdout)

    def start_session(self, command="sleep 60"):
        result = run(["tmux", "new-session", "-d", "-s", SESSION, command], env=self.base_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        created = run(["tmux", "display-message", "-p", "-t", f"={SESSION}:",
                       "#{session_created}"], env=self.base_env())
        self.assertEqual(created.returncode, 0, created.stderr)
        return datetime.datetime.fromtimestamp(int(created.stdout)).astimezone()

    def pane_started(self):
        """Return the earliest moment at which the process in the session's pane started.

        /proc gives the start in clock ticks since boot; the wall clock read before the
        boot clock gives a boot moment that is never late, so the result is never after
        the true start, and at most one tick before it.
        """
        pid = run(["tmux", "display-message", "-p", "-t", f"={SESSION}:", "#{pane_pid}"],
                  env=self.base_env())
        self.assertEqual(pid.returncode, 0, pid.stderr)
        stat = pathlib.Path(f"/proc/{int(pid.stdout)}/stat").read_text(encoding="utf-8")
        ticks = int(stat.rsplit(")", 1)[1].split()[19])
        booted = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
        seconds = booted + ticks / os.sysconf("SC_CLK_TCK")
        return datetime.datetime.fromtimestamp(seconds).astimezone()

    def test_with_no_argument_inside_tmux_it_reads_its_own_session(self):
        # The tool runs inside the tmux session ctx-demo on the private server, once the
        # test has written the file, and writes what it printed and its exit code to files.
        out, code = self.tmp / "out", self.tmp / "code"
        path = self.ctx_dir / f"{SESSION}.json"
        self.start_session(f"until [ -e {path} ]; do sleep {POLL}; done; "
                           f"{TOOL} > {out} 2>&1; echo $? > {code}; sleep 60")
        # The figure is from 50 ms after the process in the pane started, so it is this
        # session's own. A figure from the first tick of the clock after the start reads
        # as none, because jig ctx rounds the start up to the next tick.
        moment = self.pane_started() + datetime.timedelta(milliseconds=50)
        context_file(self.ctx_dir, SESSION, 1000, moment, modified=moment)
        self.assertTrue(wait_for(lambda: code.exists() and code.read_text()),
                        "the tool in tmux did not finish")
        self.assertEqual((out.read_text(), code.read_text()), (f"1000/{WINDOW}\n", "0\n"))

    def test_a_file_written_before_the_running_session_started_is_none(self):
        # The session runs, and the file is from 5 seconds before it was created: it is
        # the figure of an earlier session with the same name.
        created = self.start_session()
        context_file(self.ctx_dir, SESSION, 260000, created - datetime.timedelta(seconds=5))
        self.assert_reads(self.ctx(SESSION), "none (before session start)", 2)

    def test_a_file_written_in_the_second_the_pane_started_but_before_it_is_none(self):
        # The figure carries the second in which the process in the pane started, and the
        # file was written a millisecond before that process started: it is the figure of
        # the session that ran in the pane before, and whole seconds cannot tell them apart.
        self.start_session()
        started = self.pane_started()
        context_file(self.ctx_dir, SESSION, 260000, started.replace(microsecond=0),
                     modified=started - datetime.timedelta(milliseconds=1))
        self.assert_reads(self.ctx(SESSION), "none (before session start)", 2)

    def test_a_file_written_just_after_the_pane_started_counts(self):
        # The figure was written 50 ms after the process in the pane started, so it is
        # that session's own, also when both fall in the same second.
        self.start_session()
        moment = self.pane_started() + datetime.timedelta(milliseconds=50)
        context_file(self.ctx_dir, SESSION, 1000, moment, modified=moment)
        self.assert_reads(self.ctx(SESSION), f"1000/{WINDOW}", 0)

    def test_a_file_written_before_a_session_that_does_not_run_counts(self):
        # No session of that name runs, so the time of the file is not checked against one.
        self.start_session()
        self.write(1000, session="other")
        self.assert_reads(self.ctx("other"), f"1000/{WINDOW}", 0)


# A claude double for the supervisor that first acts as an orchestrator does after each
# step: it runs jig ctx on its own session, and exits when the answer is 3. The first
# session sees no file until the test writes one, then exits at once; the second sees the
# same file as written before it started, often in the same second, and goes on as the
# usual double with an input bar. The supervisor passes only PATH into the session, so
# the paths are written in. The first session looks for the file every POLL seconds for
# at least LIMIT seconds, the most that the test waits for it.
ROLLOVER_DOUBLE = '''#!/bin/bash
echo start >> "$HOME/ctx-starts"
export JIG_CTX_DIR=@CTX_DIR@
for attempt in $(seq @POLLS@); do
    reading=$(@TOOL@ 2>/dev/null)
    code=$?
    echo "$code $reading" >> "$HOME/ctx-readings"
    [ "$code" = 3 ] && exit 0
    [ "$reading" = "none (no file)" ] || break
    sleep @POLL@
done
exec claude-double "$@"
'''


class RolloverTest(OrchTestCase):
    def test_a_session_over_the_soft_limit_exits_and_the_fresh_one_stays_up(self):
        ctx_dir = self.tmp / "ctx"
        ctx_dir.mkdir()
        self.script("claude-double", CLAUDE_DOUBLE)
        self.script("claude", ROLLOVER_DOUBLE.replace("@CTX_DIR@", str(ctx_dir))
                    .replace("@TOOL@", str(TOOL)).replace("@POLLS@", str(round(LIMIT / POLL)))
                    .replace("@POLL@", str(POLL)))
        self.assertEqual(self.orch("start").returncode, 0, self.log())
        self.until(lambda: "none (no file)" in self.read(self.home / "ctx-readings"),
                   what="the first session's reading")
        # The status line of the first session writes 410000 tokens, over the default
        # soft limit of 400000 and under the hard one.
        context_file(ctx_dir, ORCH_SESSION, 410000, datetime.datetime.now().astimezone())
        self.until(lambda: "none (before session start)" in
                   self.read(self.home / "ctx-readings"), what="the second session's reading")
        self.until(self.ready, what="the second session's input bar")
        readings = [line for line in self.read(self.home / "ctx-readings").splitlines()
                    if not line.endswith("none (no file)")]
        self.assertEqual(readings, [f"3 410000/{WINDOW}", "2 none (before session start)"])
        # The fresh session stays up: a few polls later there is still no third start.
        time.sleep(QUIET)
        self.assertTrue(self.alive())
        self.assertEqual(self.read(self.home / "ctx-starts").splitlines(), ["start", "start"])
