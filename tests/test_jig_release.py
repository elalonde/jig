import fcntl
import hashlib
import json
import os
import pathlib
import pwd
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from tests.support import (BUSY_DELAY, COMMAND_LIMIT, LIMIT, POLL, ROOT, SHORT_CAP,
                           LoopbackServer, QuietHandler, TempTestCase, git_ok, load_tool,
                           loopback_works, run, serve, wait_for, write_conf_file)
from tests.test_ci_green import SUCCESS, FakeApi, FakeApiHandler

RELEASE = ROOT / "libexec" / "jig-release"
ACCOUNT = pwd.getpwuid(os.getuid()).pw_name
PROJECT = "demo"
LINE = "0.7"
TOKEN = "planted-token-value"
TERM = "zorblaxian"
OTHER_ACCOUNT = "spec-fixture-account"
# A second implementer account beside the account of the tests; no such account exists.
SECOND_IMPLEMENTER = "impl-fixture-account"

# The module itself, for the parts that are pure functions of git state.
release = load_tool(RELEASE, "jig_release")

# The four release targets of a product, made to run in moments. check fails when the
# tree holds a file named break-check, so that a test can break the clean-clone proof.
# check also stands in for lint A: in a git clone it needs the private terms file that
# LINT_TERMS names, and in the unpacked source archive, which is no clone, it must pass
# with no such file named at all. In the unpacked archive it also stands for a build
# that fails when a compiler wrapper is set, as sccache does with no network.
MAKEFILE = """\
.PHONY: check version-bump package package-check source-archive
check:
\ttest ! -e break-check
\tif [ -e .git ]; then test -r "$$LINT_TERMS"; \\
\telse test -z "$$LINT_TERMS" && test -z "$$RUSTC_WRAPPER"; fi
version-bump:
\tprintf '%s\\n' "$(VERSION)" > VERSION
package:
\tmkdir -p dist && git archive --format=tar.gz -o dist/demo-$$(cat VERSION).tar.gz HEAD
package-check:
\ttar -tzf dist/demo-$$(cat VERSION).tar.gz README.md > /dev/null
source-archive:
\tmkdir -p dist && git archive --format=tar.gz --prefix=demo-$$(cat VERSION)/ \\
\t\t-o dist/demo-$$(cat VERSION)-src.tar.gz HEAD
"""

CHANGELOG = """\
# Change log

Entries, newest first.

## 0.6.0

What changed: an older entry.
"""

ENTRY = """\
What changed: a new command.

Files and formats: one new file.

Migration: none.
"""

# The part of older entry files that prepare leaves out, with a line that goes on, and
# the line that prepare prints when it leaves the part out.
REQUESTED_BY = "Requested by: the owner,\nand a second reader.\n"
LEFT_OUT = ('jig release: the part "Requested by:" of the entry file is not in the '
            'change log\n')

# The change log of the release commit that prepare makes from ENTRY.
RELEASED_CHANGELOG = CHANGELOG.replace("## 0.6.0", f"## 0.7.0\n\n{ENTRY}\n## 0.6.0")

# The package rule of MAKEFILE, and one that also packs a file the build writes, so
# that this file is in the package and in no file of the tree. The private term is
# joined from two halves by printf, so that the Makefile itself does not hold it.
PACKAGE_RULE = ("package:\n\tmkdir -p dist && git archive --format=tar.gz "
                "-o dist/demo-$$(cat VERSION).tar.gz HEAD\n")
BUILT_FILE_RULE = (f"package:\n\tmkdir -p dist && printf '%s%s\\n' {TERM[:4]} {TERM[4:]} "
                   f"> built.txt && tar -czf dist/demo-$$(cat VERSION).tar.gz README.md "
                   f"built.txt\n")

TRAILER = "Co-Authored-By: Someone <someone@example.com>"


def first_line(exit_file):
    """Return the exit code line of an exit file, the line that every reader of it reads.

    The lines after it name the product commit of the run, which these tests do not set.
    """
    return exit_file.read_text(encoding="utf-8").splitlines()[0]

HOSTS = '[[host]]\nname = "ci.example.net"\naddress = "build.test"\nlocal = false\n'

# Stands in for unshare(1): drops its options and runs the command, so the offline build
# runs here without the namespace, which a test host may not allow.
# The fixture unshare runs its command with no new namespace, and marks the processes it
# starts with FIXTURE_NAMESPACE, its own process ID, so that a test can tell which calls
# ran in one namespace.
UNSHARE = ('#!/bin/sh\nwhile [ "${1#-}" != "$1" ]; do shift; done\n'
           'FIXTURE_NAMESPACE=$$; export FIXTURE_NAMESPACE\nexec "$@"\n')
FIXTURE_SCCACHE = ROOT / "tests" / "fixtures" / "sccache"
UNSHARE_REFUSED = "#!/bin/sh\necho 'unshare: unshare failed: Operation not permitted' >&2\nexit 1\n"


def report(unit, change_class):
    """Return a unit report of that change class."""
    return (f"OK\njig-report: 1\nid: {unit}\nclass: {change_class}\ncommits: none\n"
            f"checks: none\nproofs: P1=0\nstart: x  end: y  context: none\nnext: none\n---\n")


@unittest.skipUnless(loopback_works(), "no loopback network for the fake API")
class ReleaseCase(TempTestCase):
    """A product with its bare origin, a -dev repo with its own, and the fake jobs API.

    The product origin sits at someowner/somerepo.git, so that ci-green asks the fake API
    about that repository. The -dev repo has master and the line 0.7; one report is on
    master, from before the line, and three on the line.
    """

    # The name of the fixture project; a case that needs another name sets its own.
    project = PROJECT

    def setUp(self):
        super().setUp()
        self.genv = self.env()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.set_unshare(UNSHARE)
        # A plain "sccache" on PATH finds the fixture, never the account's real one.
        (self.bin / "sccache").symlink_to(FIXTURE_SCCACHE)
        self.sccache_log = self.tmp / "sccache.log"
        self.srv = self.tmp / "srv"
        (self.srv / "checks" / self.project).mkdir(parents=True)
        (self.srv / "hosts.toml").write_text(HOSTS, encoding="utf-8")
        # The socket of the private tmux server is a Unix socket path, which holds at
        # most 107 bytes. Under a deep TMPDIR, as in the clean clone of a release, the
        # test's own folder is already too deep for it, so the server gets a short
        # folder of its own under /tmp.
        self.tmux_dir = pathlib.Path(tempfile.mkdtemp(prefix="jig-test.", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmux_dir, ignore_errors=True)
        self.addCleanup(lambda: run(["tmux", "kill-server"], env=self.tmux_env()))
        self.runs = 0
        self.make_dev()
        self.make_product()
        conf = write_conf_file(self.home, self.project, self.dev, LINE, IMPL_ACCOUNT=ACCOUNT)
        (conf.parent / f"{self.project}-token").write_text(TOKEN + "\n", encoding="utf-8")
        self.entry = self.tmp / "entry.md"
        self.entry.write_text(ENTRY, encoding="utf-8")
        self.write_copy("recompute", "0", self.dev_head())

        self.api = serve(self, FakeApi())
        self.api.runs = [{"id": 11, "status": "completed"}]
        self.api.jobs = {11: [SUCCESS]}
        # The limit of prepare's wait for CI: the most that a test waits for an event,
        # so that a fixture CI that is green at once is never cut off by load.
        self.ci_wait = str(LIMIT)
        self.extra_env = {}
        # The TMPDIR of prepare when a test sets none: the scratch root of prepare then
        # lies in the test's own folder. With the TMPDIR of the suite, the build folder
        # and its lock file have one fixed name for every run, so two runs of the suite
        # at one time would share them, and one prepare would refuse for no fault of
        # the product.
        self.own_tmpdir = self.tmp / "tmpdir"
        self.own_tmpdir.mkdir()
        self.staging = self.home / "ws" / "reviews" / self.project / "release" / f"{LINE}.0"

    def git(self, *args):
        return git_ok(self.genv, *args)

    def commit(self, clone, message="fixture"):
        self.git("-C", clone, "add", "-A")
        self.git("-C", clone, "commit", "-q", "--no-verify", "-m", message)

    def make_dev(self):
        self.dev_origin = self.tmp / "dev-origin.git"
        self.dev = self.tmp / f"{self.project}-dev"
        self.git("init", "-q", "--bare", "-b", "master", self.dev_origin)
        self.git("init", "-q", "-b", "master", self.dev)
        self.git("-C", self.dev, "remote", "add", "origin", self.dev_origin)
        rows = ["name\tcommand\taccount\tcap_seconds", f"passes\techo fine\t{ACCOUNT}\t60",
                f"recompute\tjig recompute {self.project} testdata\t{OTHER_ACCOUNT}\t600"]
        self.write_files(self.dev, {"checks.tsv": "\n".join(rows) + "\n",
                                    "terms.txt": f"# private terms\n{TERM}\n",
                                    "impl/log/old1-report.md": report("old1", "minor")})
        self.commit(self.dev)
        self.git("-C", self.dev, "push", "-q", "origin", "master")
        self.git("-C", self.dev, "checkout", "-q", "-b", LINE)
        for unit, change_class in (("new1", "minor"), ("new2", "patch"), ("new3", "none")):
            self.write_files(self.dev, {f"impl/log/{unit}-report.md": report(unit, change_class)})
            self.commit(self.dev, f"log: {unit}")
        self.git("-C", self.dev, "push", "-q", "origin", LINE)

    def make_product(self):
        self.origin = self.tmp / "someowner" / "somerepo.git"
        self.git("init", "-q", "--bare", "-b", LINE, self.origin)
        seed = self.tmp / "seed"
        self.git("init", "-q", "-b", LINE, seed)
        self.write_files(seed, {"Makefile": MAKEFILE, "CHANGELOG.md": CHANGELOG,
                                "README.md": "A product.\n", "LICENSE": "License text.\n",
                                "THIRD-PARTY-NOTICES": "None.\n", "SOURCE-OFFER": "Ask.\n",
                                ".gitignore": "dist/\n"})
        self.commit(seed)
        self.git("-C", seed, "push", "-q", self.origin, LINE)
        self.product = self.tmp / self.project
        self.git("clone", "-q", "-b", LINE, self.origin, self.product)
        self.git("-C", self.product, "config", "remote.origin.pushurl", str(self.origin))

    def change_product(self, files=(), remove=()):
        """Commit a change to the product's line and push it, as a unit before the release."""
        self.write_files(self.product, dict(files))
        for name in remove:
            (self.product / name).unlink()
        self.commit(self.product, "Change the product")
        self.git("-C", self.product, "push", "-q", "origin", LINE)

    def set_unshare(self, text):
        path = self.bin / "unshare"
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def dev_head(self):
        return self.git("-C", self.dev, "rev-parse", "HEAD").strip()

    def add_rows(self, *rows):
        """Add rows to checks.tsv in -dev and push them, with a copy of recompute that stands."""
        text = (self.dev / "checks.tsv").read_text(encoding="utf-8")
        self.write_files(self.dev, {"checks.tsv": text + "".join(f"{row}\n" for row in rows)})
        self.commit(self.dev, "Add rows")
        self.git("-C", self.dev, "push", "-q", "origin", LINE)
        self.write_copy("recompute", "0", self.dev_head())

    def push_report(self, unit, change_class):
        """Push the report of one more unit to the line in -dev."""
        self.write_files(self.dev, {f"impl/log/{unit}-report.md": report(unit, change_class)})
        self.commit(self.dev, f"log: {unit}")
        self.git("-C", self.dev, "push", "-q", "origin", LINE)

    def write_copy(self, name, *lines):
        path = self.srv / "checks" / self.project / f"{name}.exit"
        path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        return path

    def tmux_env(self):
        env = self.env(TMUX_TMPDIR=str(self.tmux_dir), JIG_SRV=str(self.srv),
                       JIG_GITHUB_API=self.api.url, JIG_CI_POLL=str(POLL),
                       JIG_RELEASE_CI_WAIT=self.ci_wait,
                       PATH=f"{self.bin}:{os.environ['PATH']}",
                       FIXTURE_SCCACHE_LOG=str(self.sccache_log),
                       **{"TMPDIR": str(self.own_tmpdir), **self.extra_env})
        for key in getattr(self, "unset_env", ()):
            env.pop(key, None)
        # The compile cache of the account that runs the tests must not reach prepare:
        # its offline build would start a real sccache server. A test that wants a
        # wrapper names the fixture in extra_env.
        for key in list(env):
            if (key == "RUSTC_WRAPPER" or key.startswith("SCCACHE_")) \
                    and key not in self.extra_env:
                del env[key]
        return env

    def prepare(self, entry=None, options=()):
        """Run prepare inside a unit session of the private tmux server; return code, out, err."""
        self.runs += 1
        out = self.tmp / f"run{self.runs}"
        environment = " ".join(f"{key}={shlex.quote(value)}"
                               for key, value in self.tmux_env().items() if key.isidentifier())
        command = [str(RELEASE), self.project, "prepare", "--entry", str(entry or self.entry),
                   "--trailer", TRAILER, *options]
        script = self.tmp / f"run{self.runs}.sh"
        script.write_text(
            f"#!/bin/sh\nexport {environment}\ncd {shlex.quote(str(self.dev))}\n"
            f"{shlex.join(command)} > {out}.out 2> {out}.err\n"
            f"echo $? > {out}.part && mv {out}.part {out}.code\n", encoding="utf-8")
        script.chmod(0o755)
        started = run(["tmux", "new-session", "-d", "-s", f"{self.project}-impl-r{self.runs}",
                       str(script)], env=self.tmux_env())
        self.assertEqual(started.returncode, 0, started.stderr)
        code = pathlib.Path(f"{out}.code")
        if not wait_for(code.exists, COMMAND_LIMIT):
            self.fail("jig release prepare did not finish in its session")
        return (int(code.read_text(encoding="utf-8")),
                pathlib.Path(f"{out}.out").read_text(encoding="utf-8"),
                pathlib.Path(f"{out}.err").read_text(encoding="utf-8"))

    def origin_head(self):
        return self.git("--git-dir", self.origin, "rev-parse", LINE).strip()

    def assert_failed_at(self, result, step, reason):
        """prepare exits 1 with one line naming the step and the reason, and stages nothing."""
        code, _, err = result
        self.assertEqual(code, 1, result)
        lines = err.splitlines()
        self.assertEqual(len(lines), 1, result)
        self.assertIn(f"prepare failed at {step}: ", lines[0])
        self.assertIn(reason, lines[0])
        self.assertFalse((self.staging / "SHA256SUMS").exists())


class PreparePassTest(ReleaseCase):
    def test_prepare_commits_pushes_and_stages_the_files_with_their_sums(self):
        # A line with no v tag, green CI, a passing implementer row and a recompute row
        # of another account whose copy holds 0: prepare exits 0, the release commit of
        # 0.7.0 is on origin, and the staging directory holds the package, the source
        # archive and a SHA256SUMS that matches them. The entry file has the three parts
        # of an entry: they are the whole entry under its heading, although the line in
        # -dev holds three unit reports, and prepare says nothing of a part left out.
        before = self.origin_head()
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        head = self.origin_head()
        self.assertNotEqual(head, before)
        message = self.git("--git-dir", self.origin, "log", "-1", "--format=%B", head)
        self.assertEqual(message.strip().splitlines(), ["Release 0.7.0", "", TRAILER])
        shown = self.git("--git-dir", self.origin, "show", f"{head}:VERSION")
        self.assertEqual(shown, "0.7.0\n")
        changelog = self.git("--git-dir", self.origin, "show", f"{head}:CHANGELOG.md")
        self.assertEqual(changelog, RELEASED_CHANGELOG)
        self.assertNotIn("Requested by:", result[1])
        staged = sorted(path.name for path in self.staging.iterdir())
        self.assertEqual(staged, ["SHA256SUMS", "demo-0.7.0-src.tar.gz", "demo-0.7.0.tar.gz"])
        sums = (self.staging / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
        expected = [f"{hashlib.sha256((self.staging / name).read_bytes()).hexdigest()}  {name}"
                    for name in staged[1:]]
        self.assertEqual(sums, expected)
        exit_file = self.home / "ws" / "reviews" / PROJECT / f"r{self.runs}-passes.exit"
        self.assertEqual(first_line(exit_file), "0")
        for number, name in enumerate(release.STEPS, 1):
            self.assertIn(f"prepare {number}/7: {name}", result[1])

    def test_prepare_waits_for_a_running_ci_job_that_turns_green(self):
        # CI still runs when the release commit is pushed and succeeds two seconds later,
        # inside the 20 s allowed: prepare waits and passes.
        self.api.jobs = {11: [{"name": "build", "conclusion": None}]}
        timer = threading.Timer(2, lambda: self.api.jobs.update({11: [SUCCESS]}))
        timer.start()
        self.addCleanup(timer.cancel)
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        self.assertTrue((self.staging / "SHA256SUMS").exists())

    def test_the_clean_clone_gets_the_dev_terms_file_and_the_offline_build_gets_none(self):
        # The caller's environment names a terms file that does not exist. The product's
        # check passes in the clean clone only with a readable terms file, and in the
        # unpacked source archive only with none named: prepare passes, so the clone got
        # the -dev clone's terms.txt and the offline build got no LINT_TERMS at all.
        self.extra_env = {"LINT_TERMS": str(self.tmp / "no-such-terms.txt")}
        result = self.prepare()
        self.assertEqual(result[0], 0, result)

    def test_the_offline_build_gets_no_compiler_wrapper_that_is_not_sccache(self):
        # The caller's environment sets RUSTC_WRAPPER to a wrapper with another file
        # name. The product's check fails in the unpacked source archive when it is set,
        # so prepare passes only when the offline build got no RUSTC_WRAPPER; it starts
        # no cache server and prints no line about the cache.
        self.extra_env = {"RUSTC_WRAPPER": str(self.bin / "sccache-like")}
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assertNotIn("compile cache", out)
        self.assertFalse(self.sccache_log.exists())


class PrepareHeavyTest(ReleaseCase):
    """The host allows one heavy row at a time, and prepare runs one."""

    def test_prepare_waits_for_a_held_heavy_slot_and_then_passes(self):
        # The test holds the only slot until prepare prints that it waits for it, so
        # the wait is seen however slowly prepare reaches its heavy row. The heavy row
        # waits in jig run-check, its wait lines show in prepare's output while it
        # waits, and prepare then passes.
        heavy = self.tmp / "heavy"
        heavy.mkdir()
        (self.srv / "host.conf").write_text("HEAVY_SLOTS=1\n", encoding="utf-8")
        self.extra_env = {"JIG_HEAVY_DIR": str(heavy), "JIG_HEAVY_POLL": str(POLL)}
        with open(self.dev / "checks.tsv", "a", encoding="utf-8") as stream:
            stream.write(f"build\techo built\t{ACCOUNT}\t60\theavy\n")
        slot = release.jig_checks.Slot(1, release.jig_checks.try_slot(heavy / "1"))
        self.addCleanup(slot.release)
        os.write(slot.descriptor, b"other\tab12\tbuild\tsomeone\t-\t1\n")
        output = self.tmp / f"run{self.runs + 1}.out"
        stop = threading.Event()

        def release_when_waiting():
            # LIMIT at most, so that a prepare that never prints the line still ends and
            # the assertion below names what is missing.
            wait_for(lambda: stop.is_set() or (
                output.exists() and "every heavy slot is held, waiting" in
                output.read_text(encoding="utf-8")))
            slot.release()

        watcher = threading.Thread(target=release_when_waiting)
        watcher.start()
        self.addCleanup(watcher.join)
        self.addCleanup(stop.set)
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        self.assertIn("every heavy slot is held, waiting: slot 1: project other, unit ab12, "
                      "row build", result[1])
        self.assertRegex(result[1], r"took heavy slot 1 after [0-9]+ s")
        exit_file = self.home / "ws" / "reviews" / PROJECT / f"r{self.runs}-build.exit"
        self.assertEqual(first_line(exit_file), "0")


class ReadRowsTest(TempTestCase):
    """prepare reads every row by the rule of jig run-check, also one of another account."""

    def rows(self, *lines):
        (self.tmp / "checks.tsv").write_text(
            "\n".join(["name\tcommand\taccount\tcap_seconds", *lines]) + "\n",
            encoding="utf-8")
        return release.read_rows(self.tmp)

    def test_rows_of_four_and_five_fields_are_read(self):
        self.assertEqual(self.rows("a\ttrue\tsomeone\t60", "b\ttrue\tother\t60\theavy",
                                   "c\ttrue\tother\t60\tlight", "d\ttrue\tother\t60\t"),
                         [("a", "someone", "true"), ("b", "other", "true"),
                          ("c", "other", "true"), ("d", "other", "true")])

    def test_a_bad_weight_a_sixth_field_and_a_bad_cap_stop_prepare(self):
        # The cap is checked for a row of every account: a row that jig run-check would
        # refuse stops the release before any row runs.
        for name, rest, words in (("big", "60\thuge", "heavy or light"),
                                  ("six", "60\theavy\tx", "heavy or light"),
                                  ("nocap", "soon", "cap in seconds")):
            with self.subTest(name):
                with self.assertRaises(release.StepFailed) as caught:
                    self.rows(f"{name}\ttrue\tother\t{rest}")
                self.assertIn(f"the row {name} of", str(caught.exception))
                self.assertIn(words, str(caught.exception))


class PrepareRerunTest(ReleaseCase):
    def release_subjects(self):
        log = self.git("--git-dir", self.origin, "log", "--format=%s", LINE)
        return [line for line in log.splitlines() if line == f"Release {LINE}.0"]

    def test_a_rerun_after_a_later_step_failed_passes_on_the_same_release_commit(self):
        # The first run pushes its release commit and stops at the rows, because the copy
        # of the recompute row is missing. Once the copy is back, the second run makes no
        # commit, passes on the commit the first one pushed, and the line holds one
        # release commit.
        copy = self.srv / "checks" / PROJECT / "recompute.exit"
        copy.unlink()
        self.assert_failed_at(self.prepare(), release.STEPS[5], "the row recompute")
        pushed = self.origin_head()
        self.write_copy("recompute", "0", self.dev_head())
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        self.assertIn("which this run reuses", result[1])
        self.assertNotIn("made again as an empty commit", result[1])
        self.assertEqual(self.origin_head(), pushed)
        self.assertEqual(len(self.release_subjects()), 1)
        self.assertTrue((self.staging / "SHA256SUMS").exists())

    def test_a_rerun_after_a_new_unit_report_uses_the_same_release_commit(self):
        # The first run stops at the rows. Then one more unit pushes its report to -dev,
        # as units do between two runs. The second run has the same entry file, so it
        # passes on the release commit of the first, and the line holds only that one.
        copy = self.srv / "checks" / PROJECT / "recompute.exit"
        copy.unlink()
        self.assert_failed_at(self.prepare(), release.STEPS[5], "the row recompute")
        pushed = self.origin_head()
        self.push_report("new4", "patch")
        self.write_copy("recompute", "0", self.dev_head())
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.origin_head(), pushed)
        self.assertEqual(len(self.release_subjects()), 1)

    def test_a_rerun_pushes_the_release_commit_whose_first_push_was_refused(self):
        # The origin refuses the first push, so the release commit stays in the clone,
        # one commit ahead of origin. Once the origin accepts pushes again, the second
        # run pushes that same commit and passes.
        before = self.origin_head()
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        self.assert_failed_at(self.prepare(), release.STEPS[0], f"git push origin {LINE} failed")
        made = self.git("-C", self.product, "rev-parse", "HEAD").strip()
        self.assertNotEqual(made, before)
        self.assertEqual(self.origin_head(), before)
        hook.unlink()
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.origin_head(), made)
        self.assertEqual(len(self.release_subjects()), 1)

    def test_a_rerun_with_a_changed_entry_makes_a_second_release_commit(self):
        # The entry changes between two runs that both stop at the rows: the tree of the
        # second run differs from the first release commit, so a second one is made.
        (self.srv / "checks" / PROJECT / "recompute.exit").unlink()
        self.assert_failed_at(self.prepare(), release.STEPS[5], "the row recompute")
        self.entry.write_text(ENTRY.replace("a new command", "two new commands"),
                              encoding="utf-8")
        self.assert_failed_at(self.prepare(), release.STEPS[5], "the row recompute")
        self.assertEqual(len(self.release_subjects()), 2)

    def push_fix(self):
        """Push a fix commit on top of the line, as a unit does after a failed row."""
        (self.product / "fix.txt").write_text("a fix\n", encoding="utf-8")
        self.commit(self.product, f"Fix a fault that a row found\n\n{TRAILER}")
        self.git("-C", self.product, "push", "-q", "origin", LINE)
        return self.origin_head()

    def test_a_rerun_after_a_fix_commit_makes_the_release_commit_again_empty(self):
        # The first run pushes Release <X.Y.Z> and stops at a row; a fix commit is
        # pushed on top of it. The rerun with the same entry finds the entry and the
        # version in the tree already: it makes a second, empty release commit with the
        # trailer and the tree of the fix, pushes it, says so, and passes on it. The
        # line holds the first release commit, the fix and the second one, in order.
        copy = self.srv / "checks" / PROJECT / "recompute.exit"
        copy.unlink()
        self.assert_failed_at(self.prepare(), release.STEPS[5], "the row recompute")
        first = self.origin_head()
        fix = self.push_fix()
        self.write_copy("recompute", "0", self.dev_head())
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        again = self.origin_head()
        self.assertIn(f"jig release: the entry and the version are already in the tree; "
                      f"release commit {again} made again as an empty commit", result[1])
        log = self.git("--git-dir", self.origin, "log", "--format=%H %s", "-3", LINE)
        self.assertEqual([line.split(" ", 1)[0] for line in log.splitlines()],
                         [again, fix, first])
        self.assertEqual(self.git("--git-dir", self.origin, "log", "-1", "--format=%s",
                                  again).strip(), f"Release {LINE}.0")
        self.assertIn(TRAILER, self.git("--git-dir", self.origin, "log", "-1",
                                        "--format=%b", again))
        self.assertEqual(self.git("--git-dir", self.origin, "rev-parse", f"{again}^{{tree}}"),
                         self.git("--git-dir", self.origin, "rev-parse", f"{fix}^{{tree}}"))
        self.assertTrue((self.staging / "SHA256SUMS").exists())

    def test_a_rerun_after_a_fix_with_a_changed_entry_makes_a_release_commit_with_it(self):
        # The entry changes as well as the fix: the release commit made then holds the
        # new entry, so it is not empty, and no line says it was made again.
        (self.srv / "checks" / PROJECT / "recompute.exit").unlink()
        self.assert_failed_at(self.prepare(), release.STEPS[5], "the row recompute")
        fix = self.push_fix()
        self.entry.write_text(ENTRY.replace("a new command", "two new commands"),
                              encoding="utf-8")
        result = self.prepare()
        self.assert_failed_at(result, release.STEPS[5], "the row recompute")
        self.assertNotIn("made again as an empty commit", result[1])
        made = self.origin_head()
        self.assertNotEqual(made, fix)
        changed = self.git("--git-dir", self.origin, "diff", "--name-only", fix, made)
        self.assertEqual(changed.split(), ["CHANGELOG.md"])
        self.assertEqual(len(self.release_subjects()), 2)


class PrepareFailTest(ReleaseCase):
    def test_prepare_without_a_trailer_exits_2_and_makes_no_commit(self):
        # The release commit must carry its trailer, so a command line without one is a
        # usage error, found before the clone is touched.
        before = self.git("-C", self.product, "rev-parse", "HEAD")
        result = run([RELEASE, PROJECT, "prepare", "--entry", self.entry], env=self.tmux_env())
        self.assertEqual(result.returncode, 2, result)
        self.assertIn("--trailer <line>", result.stderr)
        self.assertEqual(self.git("-C", self.product, "rev-parse", "HEAD"), before)
        self.assertEqual(self.git("-C", self.product, "status", "--porcelain"), "")
        self.assertEqual(self.origin_head(), before.strip())

    def test_a_private_term_in_a_file_that_only_the_package_holds_stops_prepare(self):
        # The product's package rule writes the term into a file at build time and packs
        # it; no file of the tree holds the term. The scan of the unpacked package finds
        # it, and prepare stops at the terms step.
        self.assertIn(PACKAGE_RULE, MAKEFILE)
        self.change_product({"Makefile": MAKEFILE.replace(PACKAGE_RULE, BUILT_FILE_RULE)})
        self.assert_failed_at(self.prepare(), release.STEPS[4], "jig terms check exited 1")

    def test_an_entry_file_that_cannot_become_an_entry_is_refused_before_the_first_step(self):
        # An entry file without its part Migration:, and one with a heading of its own:
        # prepare exits 1 with one line that gives the reason, starts no step, and
        # leaves the clone and its origin as they were.
        before = self.origin_head()
        for text, reason in (
                (ENTRY.replace("Migration: none.\n", ""),
                 "the entry file has no part 'Migration:'"),
                (ENTRY + "\n## More\n",
                 "the entry file holds a heading '## ', which prepare writes itself")):
            with self.subTest(reason=reason):
                self.entry.write_text(text, encoding="utf-8")
                code, out, err = self.prepare()
                self.assertEqual((code, out), (1, ""), err)
                self.assertEqual(err, f"jig release: refused: entry: {reason}\n")
                self.assertEqual(self.git("-C", self.product, "rev-parse", "HEAD").strip(),
                                 before)
                self.assertEqual(self.origin_head(), before)
                self.assertEqual(self.git("-C", self.product, "status", "--porcelain"), "")

    def test_a_clone_without_a_push_url_fails_before_any_commit(self):
        self.git("-C", self.product, "config", "--unset", "remote.origin.pushurl")
        before = self.git("-C", self.product, "rev-parse", "HEAD")
        self.assert_failed_at(self.prepare(), release.STEPS[0], "remote.origin.pushurl")
        self.assertEqual(self.git("-C", self.product, "rev-parse", "HEAD"), before)

    def test_a_red_ci_run_on_the_release_commit_stops_prepare(self):
        # The release commit is pushed, but one CI job of it failed: prepare stops at the
        # CI step, and nothing is staged.
        self.api.jobs = {11: [SUCCESS, {"name": "tests", "conclusion": "failure"}]}
        self.assert_failed_at(self.prepare(), release.STEPS[1], "ci-green exited 1")
        self.assertFalse(self.staging.exists())

    def test_a_ci_job_still_running_at_the_cap_stops_prepare(self):
        self.ci_wait = "1"
        self.api.jobs = {11: [{"name": "build", "conclusion": None}]}
        self.assert_failed_at(self.prepare(), release.STEPS[1], "CI not finished")

    def test_a_failing_check_in_the_clean_clone_stops_prepare(self):
        # The pushed tree holds the file that makes the product's own check fail.
        self.change_product({"break-check": "x\n"})
        self.assert_failed_at(self.prepare(), release.STEPS[2], "make check exited")
        self.assertFalse(self.staging.exists())

    def test_an_unshare_that_is_refused_stops_the_offline_build_with_that_reason(self):
        self.set_unshare(UNSHARE_REFUSED)
        self.assert_failed_at(self.prepare(), release.STEPS[2], "unshare is not allowed")
        self.assertFalse(self.staging.exists())

    def test_a_release_commit_without_a_source_offer_stops_prepare(self):
        self.change_product(remove=["SOURCE-OFFER"])
        self.assert_failed_at(self.prepare(), release.STEPS[3], "no file SOURCE-OFFER")

    def test_a_private_term_in_a_staged_file_stops_prepare(self):
        self.change_product({"notes.txt": f"a note about {TERM.upper()}\n"})
        self.assert_failed_at(self.prepare(), release.STEPS[4], "jig terms check exited 1")

    def test_a_failing_implementer_row_stops_prepare(self):
        with open(self.dev / "checks.tsv", "a", encoding="utf-8") as stream:
            stream.write(f"fails\texit 3\t{ACCOUNT}\t60\n")
        self.assert_failed_at(self.prepare(), release.STEPS[5], "the row fails exited 3")

    def test_a_staging_place_that_cannot_be_made_fails_with_one_line(self):
        # The release directory is a file, so the staging directory cannot be made: the
        # disk error is reported as a failed step, not as a traceback.
        release_dir = self.home / "ws" / "reviews" / PROJECT / "release"
        release_dir.parent.mkdir(parents=True)
        release_dir.write_text("in the way\n", encoding="utf-8")
        result = self.prepare()
        self.assertEqual(result[0], 1, result)
        self.assertEqual(len(result[2].splitlines()), 1, result)
        self.assertIn(f"prepare failed at {release.STEPS[0]}: ", result[2])
        self.assertNotIn("Traceback", result[2])

    def test_a_missing_copy_of_the_recompute_row_stops_prepare(self):
        (self.srv / "checks" / PROJECT / "recompute.exit").unlink()
        self.assert_failed_at(self.prepare(), release.STEPS[5], "the row recompute")


class PrepareScratchTest(ReleaseCase):
    """prepare works in scratch folders under a scratch root, and removes each one.

    The product's check writes what it sees into files outside the clone: in the clone
    and in the unpacked source archive of the offline build, TMPDIR and its working
    folder.
    """

    def setUp(self):
        super().setUp()
        self.seen = self.tmp / "seen-clone"
        self.seen_offline = self.tmp / "seen-offline"
        self.sleeper = self.tmp / "sleeper"

    def record_check(self, extra=""):
        """Give the product a check that records what it sees, then runs extra in the clone."""
        record = (f"\tif [ -e .git ]; then printf '%s\\n%s\\n' \"$$TMPDIR\" \"$$PWD\" "
                  f"> {self.seen}; else printf '%s\\n%s\\n' \"$$TMPDIR\" \"$$PWD\" "
                  f"> {self.seen_offline}; fi\n")
        if extra:
            record += f"\tif [ -e .git ]; then {extra}; fi\n"
        self.change_product({"Makefile": MAKEFILE.replace("check:\n", "check:\n" + record, 1)})

    def seen_lines(self):
        return self.seen.read_text(encoding="utf-8").splitlines()

    def assert_only_the_lock_file(self, root):
        # The build folder goes at the end of its step; the lock file beside it stays,
        # and holds no lock once its run has ended.
        self.assertEqual(list(root.iterdir()), [root / f"jig-build-{PROJECT}.lock"])

    def assert_scratch_line(self, out, root):
        # The line of the free space comes in the step of the clean-clone proof, before
        # any of its work, with one decimal place.
        lines = out.splitlines()
        first = lines.index("jig release: prepare 3/7: the clean-clone proof")
        line = lines[first + 1]
        self.assertTrue(line.startswith(f"jig release: scratch root {root}: "), out)
        self.assertRegex(line, r": [0-9]+\.[0-9] GiB free$")

    def test_with_tmpdir_and_no_key_the_clone_and_its_temporary_files_are_under_tmpdir(self):
        # TMPDIR names a folder that does not exist yet, and the conf file has no
        # SCRATCH_DIR: prepare makes the folder with mode 700, prints its free space,
        # clones into the build folder of the project there, runs each make of the
        # proof, also the offline build, with TMPDIR set to tmp/ of that folder, builds
        # the archive in offline/source/, and passes with no build folder left.
        root = self.tmp / "scratch-from-tmpdir"
        self.extra_env = {"TMPDIR": str(root)}
        self.record_check()
        code, out, err = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assert_scratch_line(out, root)
        temporary, clone = map(pathlib.Path, self.seen_lines())
        build = root / f"jig-build-{PROJECT}"
        self.assertEqual(temporary, build / "tmp")
        self.assertEqual(clone, build / "clone")
        offline_tmp, offline = map(pathlib.Path, self.seen_offline.read_text(
            encoding="utf-8").splitlines())
        self.assertEqual(offline_tmp, temporary)
        self.assertEqual(offline, build / "offline" / "source")
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        self.assert_only_the_lock_file(root)
        self.assertEqual(err, "")

    def test_a_second_run_builds_at_the_same_paths_and_finds_nothing_of_an_old_build(self):
        # A first run passes. Then a file stands in the build folder, one in
        # clone/target/, and the mount folder that flatpak-builder keeps in its state
        # folder under TMPDIR, as a run that SIGKILL ended leaves them. A second run on
        # the same release commit clones and builds at the same paths as the first, the
        # first make of its step sees none of them, and the build folder was made again
        # with mode 700.
        root = self.tmp / "scratch-from-tmpdir"
        self.extra_env = {"TMPDIR": str(root)}
        build = root / f"jig-build-{PROJECT}"
        stale, old_output = build / "left-by-a-killed-run", build / "clone" / "target" / "old"
        mount = build / "tmp" / "flatpak-builder" / "rofiles" / "rofiles-test"
        planted = self.tmp / "planted"
        self.record_check(f"if [ -e {stale} ] || [ -e {old_output} ] || [ -e {mount} ]; "
                          f"then echo present; "
                          f"else echo absent; fi > {planted}; "
                          f"stat -c %a {build} >> {planted}")
        first = self.prepare()
        self.assertEqual(first[0], 0, first)
        paths = (self.seen_lines(), self.seen_offline.read_text(encoding="utf-8"))
        old_output.parent.mkdir(parents=True)
        stale.write_text("old\n", encoding="utf-8")
        old_output.write_text("old\n", encoding="utf-8")
        mount.mkdir(parents=True)
        second = self.prepare()
        self.assertEqual(second[0], 0, second)
        self.assertEqual((self.seen_lines(), self.seen_offline.read_text(encoding="utf-8")),
                         paths)
        self.assertEqual(planted.read_text(encoding="utf-8").split(), ["absent", "700"])
        self.assert_only_the_lock_file(root)

    @unittest.skipIf(os.geteuid() == 0, "root removes a file from a directory of any mode")
    def test_a_build_folder_that_cannot_be_removed_fails_the_step_with_its_line(self):
        # The build folder holds a file in a folder without write permission, so the
        # removal before the clean-clone proof cannot empty it: the step fails with the
        # one line that names the build folder, and no clone is made.
        root = self.tmp / "scratch-from-tmpdir"
        self.extra_env = {"TMPDIR": str(root)}
        build = root / f"jig-build-{PROJECT}"
        locked = build / "locked"
        locked.mkdir(parents=True)
        (locked / "file").write_text("old\n", encoding="utf-8")
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        code, out, err = result = self.prepare()
        self.assertEqual(code, 1, result)
        self.assertIn("jig release: prepare 3/7: the clean-clone proof", out)
        self.assertEqual(err.splitlines(), [f"jig release: build folder {build} not removed"])
        self.assertFalse((build / "clone").exists())
        self.assertFalse((self.staging / "SHA256SUMS").exists())

    def test_the_scratch_folder_is_gone_after_a_clean_clone_proof_that_fails(self):
        # The product's check fails in the clone: prepare fails at the clean-clone
        # proof, and the scratch folder of that step is gone from the root.
        root = self.tmp / "scratch-from-tmpdir"
        self.extra_env = {"TMPDIR": str(root)}
        self.change_product({"break-check": "x\n"})
        result = self.prepare()
        self.assert_failed_at(result, "the clean-clone proof", "make check exited")
        self.assertTrue(root.is_dir())
        self.assert_only_the_lock_file(root)

    def test_the_key_of_the_conf_file_wins_over_tmpdir(self):
        # SCRATCH_DIR starts with ~ and TMPDIR names another folder: the scratch folder
        # is under the key's folder in the home of the account.
        conf = self.home / ".config" / "jig" / f"{PROJECT}.conf"
        with open(conf, "a", encoding="utf-8") as stream:
            stream.write("SCRATCH_DIR=~/scratch-from-key\n")
        self.extra_env = {"TMPDIR": str(self.tmp / "scratch-from-tmpdir")}
        self.record_check()
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        root = self.home / "scratch-from-key"
        self.assert_scratch_line(out, root)
        self.assertEqual(pathlib.Path(self.seen_lines()[0]).parent.parent, root)
        self.assertFalse((self.tmp / "scratch-from-tmpdir").exists())

    def test_with_neither_key_nor_tmpdir_the_root_is_in_the_cache_of_the_home(self):
        # No SCRATCH_DIR and no TMPDIR: the root is ~/.cache/jig/<project>/tmp/ of the
        # account, made with its parents.
        self.unset_env = ("TMPDIR",)
        self.record_check()
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        root = self.home / ".cache" / "jig" / PROJECT / "tmp"
        self.assert_scratch_line(out, root)
        self.assertEqual(pathlib.Path(self.seen_lines()[0]).parent.parent, root)
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)

    def test_a_run_with_no_scratch_root_of_its_own_leaves_nothing_in_the_suite_tmpdir(self):
        # The suite runs with TMPDIR set to an empty fixture folder, and the test sets
        # neither TMPDIR nor SCRATCH_DIR of its own: prepare passes with its scratch root
        # in the test's own folder, and the fixture folder stays empty, with no build
        # folder and no lock file that another run of the suite could meet.
        suite_tmpdir = self.tmp / "suite-tmpdir"
        suite_tmpdir.mkdir()
        self.record_check()
        with mock.patch.dict(os.environ, {"TMPDIR": str(suite_tmpdir)}):
            code, _, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assertEqual(list(suite_tmpdir.iterdir()), [])
        self.assertEqual(pathlib.Path(self.seen_lines()[0]).parent.parent, self.own_tmpdir)

    def test_sigterm_during_a_make_stops_its_children_and_leaves_no_scratch_folder(self):
        # The product's check starts a long sleep in the background and waits for it.
        # SIGTERM to prepare while it waits: the sleep, a child of the make, is gone,
        # the scratch folder of the step is gone, and prepare names the step and exits 1.
        root = self.tmp / "scratch-from-tmpdir"
        self.extra_env = {"TMPDIR": str(root)}
        self.record_check(f"sleep 60 & echo $$! > {self.sleeper}.part; "
                          f"mv {self.sleeper}.part {self.sleeper}; wait")
        process = subprocess.Popen(
            [str(RELEASE), PROJECT, "prepare", "--entry", str(self.entry), "--trailer",
             TRAILER], env=self.tmux_env(), cwd=self.dev, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        wait_for(lambda: self.sleeper.exists() or process.poll() is not None)
        self.assertTrue(self.sleeper.exists(), "the product's check did not start")
        sleeper = int(self.sleeper.read_text(encoding="utf-8"))
        self.addCleanup(lambda: process_runs(sleeper) and os.kill(sleeper, signal.SIGKILL))
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=LIMIT)
        self.assertEqual(process.returncode, 1, (out, err))
        self.assertEqual(err.splitlines(), [
            "jig release: prepare failed at the clean-clone proof: stopped by SIGTERM"])
        self.assertFalse(process_runs(sleeper))
        self.assert_only_the_lock_file(root)
        self.assertEqual(self.git("-C", self.product, "status", "--porcelain"), "")

    @unittest.skipIf(os.geteuid() == 0, "root removes a file from a directory of any mode")
    def test_a_scratch_folder_that_cannot_be_removed_is_named(self):
        # The product's check leaves a file in a folder without write permission inside
        # the scratch folder: the removal fails, prepare names the folder in one line,
        # and the release still passes.
        root = self.tmp / "scratch-from-tmpdir"
        self.extra_env = {"TMPDIR": str(root)}
        self.record_check('mkdir "$$TMPDIR/locked" && touch "$$TMPDIR/locked/file" '
                          '&& chmod 500 "$$TMPDIR/locked"')
        self.addCleanup(lambda: [path.chmod(0o700) for path in root.glob("*/tmp/locked")])
        code, _, err = result = self.prepare()
        self.assertEqual(code, 0, result)
        folder = pathlib.Path(self.seen_lines()[0]).parent
        self.assertEqual(err.splitlines(),
                         [f"jig release: scratch folder {folder} not removed"])
        self.assertTrue(folder.exists())


# Jobs of the fake CI run: one still running, and one that has failed.
RUNNING = {"name": "build", "conclusion": None}
FAILED_JOB = {"name": "build", "conclusion": "failure"}


def ci_green_processes(product):
    """Return the IDs of the running ci-green processes that wait for CI of product."""
    found = []
    for entry in pathlib.Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            words = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if any(word.endswith(b"/ci-green") for word in words) \
                and str(product).encode() in words and process_runs(int(entry.name)):
            found.append(int(entry.name))
    return found


class PrepareCiWaitTest(ReleaseCase):
    """prepare runs the clean-clone proof while it waits for CI on the release commit.

    The fake CI run stays running until the test changes it, and the product's check in
    the clean clone can mark its start or sleep, so that each test decides which of the
    two ends first.
    """

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "scratch-from-tmpdir"
        self.extra_env = {"TMPDIR": str(self.root)}
        self.api.jobs = {11: [RUNNING]}
        # Far beyond the time that a test waits for prepare, so that a wait for CI ends
        # in a test only by its result or because prepare ended it.
        self.ci_wait = str(5 * COMMAND_LIMIT)
        self.mark = self.tmp / "proof-started"
        self.sleeper = self.tmp / "sleeper"
        self.termed = self.tmp / "make-got-sigterm"
        self.ended = self.tmp / "make-ended"
        self.go = self.tmp / "make-may-end"
        self.addCleanup(self.end_left_processes)

    def end_left_processes(self):
        # A broken prepare may leave its commands running; they must not outlive the test.
        for pid in ci_green_processes(self.product):
            os.kill(pid, signal.SIGKILL)
        for path in (self.sleeper, self.termed):
            text = path.read_text(encoding="utf-8").strip() if path.exists() else ""
            if text.isdigit() and process_runs(int(text)):
                os.kill(int(text), signal.SIGKILL)

    def clone_check(self, command):
        """Give the product a check that first runs command, in the clean clone only."""
        line = f"\tif [ -e .git ]; then {command}; fi\n"
        self.change_product({"Makefile": MAKEFILE.replace("check:\n", "check:\n" + line, 1)})

    def sleeping_check(self):
        """Give the product a check that sleeps in the clean clone and names its sleep."""
        self.clone_check(f"sleep 600 & echo $$! > {self.sleeper}.part; "
                         f"mv {self.sleeper}.part {self.sleeper}; wait")

    def check_that_ends_when_told(self):
        """Give the product a check that sleeps in the clean clone and, after SIGTERM,
        ends only once the test writes the mark go.

        At SIGTERM it writes its process ID into the mark termed and waits for go. As
        its last act it writes into the mark ended whether the build folder still exists
        then, so a build folder that went while the check still ran shows as "gone". The
        end comes on an event the test controls, never after a fixed time, so a busy host
        can only make the test slower. A prepare that removed the build folder before the
        check ended would do so while the check still waits for go, and the watch of
        watch_the_removal() sees the check alive then.
        """
        build = self.root / f"jig-build-{PROJECT}"
        self.clone_check(
            f"trap 'trap \"\" TERM; echo $$$$ > {self.termed}; "
            f"while [ ! -e {self.go} ]; do sleep {POLL}; done; "
            f"if [ -d {build} ]; then echo present; else echo gone; fi > {self.ended}.part; "
            f"mv {self.ended}.part {self.ended}; exit 1' TERM; "
            f"sleep 600 & echo $$! > {self.sleeper}.part; mv {self.sleeper}.part {self.sleeper}; "
            f"wait")
        self.watch_the_removal()

    def watch_the_removal(self):
        """Note, at the moment the build folder goes, which processes of the check run.

        The folder exists from before the check starts; the watch begins once the check
        has its SIGTERM, and records whether the check or its sleep still runs at the
        first poll that finds the folder gone.
        """
        build = self.root / f"jig-build-{PROJECT}"
        self.left_at_removal = []

        def note():
            self.left_at_removal.append([
                pid for pid in (int(path.read_text(encoding="utf-8")) for path in
                                (self.termed, self.sleeper)) if process_runs(pid)])

        self.when(lambda: self.termed.exists() and not build.exists(), note)

    def tell_the_make_to_end(self, process, sent):
        """Write the mark go BUSY_DELAY after sent() first holds, or at once when prepare
        has ended.

        sent() says that the second event has reached prepare. A prepare that let that
        event cut short its wait for the check would remove the build folder within
        BUSY_DELAY, while the check still waits; the end of prepare writes go too, so
        that a prepare that left the check behind does not leave it waiting.
        """
        since = []

        def ready():
            if process.poll() is not None:
                return True
            if not since and sent():
                since.append(time.monotonic())
            return bool(since) and time.monotonic() - since[0] >= BUSY_DELAY

        self.when(ready, lambda: self.go.write_text("", encoding="utf-8"))

    def assert_the_make_ended_before_the_build_folder_went(self):
        self.assertEqual(self.ended.read_text(encoding="utf-8"), "present\n")
        # The watch polls, so its note may come a moment after prepare has ended.
        wait_for(lambda: self.left_at_removal)
        self.assertEqual(self.left_at_removal, [[]])
        self.assertFalse(process_runs(int(self.termed.read_text(encoding="utf-8"))))
        self.assertFalse(process_runs(int(self.sleeper.read_text(encoding="utf-8"))))
        self.assert_only_the_lock_file()

    def when(self, ready, action):
        """Do action once ready() holds, watched from a thread until the test ends."""
        done = threading.Event()

        def watch():
            while not done.is_set():
                if ready():
                    action()
                    return
                done.wait(POLL)

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(done.set)

    def start_prepare(self, options=()):
        """Start prepare outside tmux, for a run that ends before the rows."""
        process = subprocess.Popen(
            [str(RELEASE), PROJECT, "prepare", "--entry", str(self.entry), "--trailer",
             TRAILER, *options], env=self.tmux_env(), cwd=self.dev, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        return process

    def finish(self, process):
        out, err = process.communicate(timeout=COMMAND_LIMIT)
        return process.returncode, out, err

    def wait_for(self, path, process):
        wait_for(lambda: path.exists() or process.poll() is not None)
        self.assertTrue(path.exists(), f"{path.name} did not appear")

    def assert_only_the_lock_file(self):
        self.assertEqual(list(self.root.iterdir()), [self.root / f"jig-build-{PROJECT}.lock"])

    def test_the_proof_runs_while_ci_is_awaited_and_the_wait_is_logged_as_one_block(self):
        # CI turns green only once the product's check in the clean clone has written
        # its mark, within the limit of the wait. prepare passes, so the proof
        # ran before the wait ended. The log holds the output of the wait as one block,
        # after the last command of the proof.
        self.clone_check(f"touch {self.mark}")
        self.when(self.mark.exists, lambda: self.api.jobs.update({11: [SUCCESS]}))
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assertIn("jig release: prepare 2/7: CI green on the release commit\n"
                      "jig release: prepare 3/7: the clean-clone proof\n", out)
        log = pathlib.Path(out.split("; output in ", 1)[1].splitlines()[0])
        lines = log.read_text(encoding="utf-8").splitlines()
        block = lines.index("the output of ci-green, which exited 0:")
        commands = [at for at, line in enumerate(lines) if line.startswith("$ ")]
        wait = min(at for at in commands if "/ci-green --wait " in lines[at])
        clone = min(at for at in commands if lines[at].startswith("$ git clone "))
        offline = max(at for at in commands if "unshare -rn make" in lines[at])
        self.assertLess(wait, clone)
        self.assertGreater(block, offline)

    def test_a_wait_that_fails_during_a_make_of_the_proof_ends_it_and_fails_at_ci(self):
        # The product's check in the clean clone sleeps, and CI fails once it sleeps:
        # prepare fails at the step of CI with the reason of ci-green, the sleep of the
        # check is gone, and so is the build folder.
        self.sleeping_check()
        self.when(self.sleeper.exists, lambda: self.api.jobs.update({11: [FAILED_JOB]}))
        process = self.start_prepare()
        result = self.finish(process)
        self.assert_failed_at(result, "CI green on the release commit", "ci-green exited 1")
        self.assertFalse(process_runs(int(self.sleeper.read_text(encoding="utf-8"))))
        self.assert_only_the_lock_file()

    def test_a_proof_that_fails_while_ci_is_awaited_ends_the_wait_and_fails_there(self):
        # CI keeps running, and the product's check fails in the clean clone: prepare
        # fails at the clean-clone proof at once, and no ci-green is left running.
        self.change_product({"break-check": ""})
        result = self.finish(self.start_prepare())
        self.assert_failed_at(result, "the clean-clone proof", "make check exited")
        self.assertEqual(ci_green_processes(self.product), [])
        self.assert_only_the_lock_file()

    def test_sigterm_while_the_proof_and_the_wait_run_ends_both(self):
        # CI keeps running and the product's check sleeps in the clean clone. SIGTERM to
        # prepare then: it fails at the clean-clone proof and exits 1, with neither the
        # sleep nor ci-green left running and no build folder.
        self.sleeping_check()
        process = self.start_prepare()
        self.wait_for(self.sleeper, process)
        waits = ci_green_processes(self.product)
        self.assertEqual(len(waits), 1, waits)
        process.send_signal(signal.SIGTERM)
        code, out, err = self.finish(process)
        self.assertEqual(code, 1, (out, err))
        self.assertEqual(err.splitlines(), [
            "jig release: prepare failed at the clean-clone proof: stopped by SIGTERM"])
        self.assertFalse(process_runs(int(self.sleeper.read_text(encoding="utf-8"))))
        self.assertFalse(process_runs(waits[0]))
        self.assert_only_the_lock_file()

    def test_sigterm_after_a_failed_wait_does_not_cut_short_the_end_of_the_make(self):
        # The product's check sleeps in the clean clone. CI fails while it sleeps, so
        # prepare stops the make; once the make has its SIGTERM, the test sends SIGTERM
        # to prepare, and the make ends only BUSY_DELAY after that. prepare ignores the
        # signal: it waits for the make, and only then removes the build folder. It
        # fails at the step of CI and exits 1.
        self.check_that_ends_when_told()
        self.when(self.sleeper.exists, lambda: self.api.jobs.update({11: [FAILED_JOB]}))
        process = self.start_prepare()
        stopped = []

        def stop():
            process.send_signal(signal.SIGTERM)
            stopped.append(True)

        self.when(self.termed.exists, stop)
        self.tell_the_make_to_end(process, lambda: bool(stopped))
        result = self.finish(process)
        self.assert_failed_at(result, "CI green on the release commit", "ci-green exited 1")
        self.assert_the_make_ended_before_the_build_folder_went()

    def test_a_wait_that_fails_after_sigterm_does_not_cut_short_the_end_of_the_make(self):
        # The product's check sleeps in the clean clone. SIGTERM to prepare, so it
        # stops the make; once the make has its SIGTERM, CI fails, and the make ends only
        # BUSY_DELAY after ci-green has exited with that failure. The failure does not
        # stop the wait for the make: the build folder goes only after it, and prepare
        # fails at the clean-clone proof, the step of the SIGTERM that came first, and
        # exits 1.
        self.check_that_ends_when_told()
        process = self.start_prepare()
        self.wait_for(self.sleeper, process)
        failed = []

        def fail_ci():
            self.api.jobs.update({11: [FAILED_JOB]})
            failed.append(True)

        self.when(self.termed.exists, fail_ci)
        self.tell_the_make_to_end(
            process, lambda: bool(failed) and not ci_green_processes(self.product))
        process.send_signal(signal.SIGTERM)
        code, out, err = self.finish(process)
        self.assertEqual(code, 1, (out, err))
        self.assertEqual(err.splitlines(), [
            "jig release: prepare failed at the clean-clone proof: stopped by SIGTERM"])
        self.assert_the_make_ended_before_the_build_folder_went()

    def test_a_run_that_could_not_start_fails_prepare_at_ci_without_its_whole_wait(self):
        # GitHub completed the only run of the release commit with startup_failure and
        # no job, while the product's check sleeps in the clean clone. The wait for CI
        # is longer than the test waits for prepare, so only an early end passes:
        # prepare fails at the step of CI with the line of that run in its own line,
        # the sleep of the check is gone if it started, and so is the build folder.
        self.api.runs = [{"id": 11, "status": "completed", "conclusion": "startup_failure"}]
        self.api.jobs = {11: []}
        self.sleeping_check()
        result = self.finish(self.start_prepare())
        self.assert_failed_at(result, "CI green on the release commit",
                              "ci-green exited 1: ci-green: run 11 cannot turn green: "
                              "conclusion startup_failure, 0 job(s)")
        if self.sleeper.exists():
            self.assertFalse(process_runs(int(self.sleeper.read_text(encoding="utf-8"))))
        self.assert_only_the_lock_file()

    # The record of a result of CI that is not green, which prepare writes only with
    # --no-ci-block, for publish and verify to read.
    def ci_record(self):
        return self.home / "ws" / "reviews" / PROJECT / "release" / f"{LINE}.0-ci.txt"

    def test_with_no_ci_block_a_red_run_lets_the_release_go_on_and_names_each_run(self):
        # A run with a failed job fails prepare at the step of CI. With --no-ci-block
        # and the same entry file, the run is in progress until the product's check in
        # the clean clone has started; then it fails, and that check ends only once the
        # wait for CI has ended. prepare passes on the same release commit: it names
        # both runs of the commit and that the release goes on, in its output, its log
        # and the record, stages its files, and its last line names the option.
        self.clone_check(f"touch {self.mark}; while [ ! -e {self.go} ]; do sleep {POLL}; done")
        red = {"id": 11, "status": "completed", "conclusion": "failure"}
        green = {"id": 12, "status": "completed", "conclusion": "success"}
        self.api.runs = [red, green]
        self.api.jobs = {11: [FAILED_JOB], 12: [SUCCESS]}
        self.go.write_text("", encoding="utf-8")
        self.assert_failed_at(self.prepare(), release.STEPS[1], "ci-green exited 1")
        head = self.origin_head()
        self.go.unlink()
        self.mark.unlink(missing_ok=True)
        self.api.runs = [{"id": 11, "status": "in_progress"}, green]
        self.api.jobs = {11: [RUNNING], 12: [SUCCESS]}
        failed = []

        def fail_ci():
            self.api.runs = [red, green]
            self.api.jobs = {11: [FAILED_JOB], 12: [SUCCESS]}
            failed.append(True)

        self.when(self.mark.exists, fail_ci)
        self.when(lambda: bool(failed) and not ci_green_processes(self.product),
                  lambda: self.go.write_text("", encoding="utf-8"))
        code, out, _ = result = self.prepare(options=("--no-ci-block",))
        self.assertEqual(code, 0, result)
        self.assertEqual(self.origin_head(), head)
        named = [f"jig release: CI run 11 of {head}: completed, conclusion failure",
                 f"jig release: CI run 12 of {head}: completed, conclusion success",
                 "jig release: CI not green on the release commit; the release goes on "
                 "(--no-ci-block)"]
        lines = out.splitlines()
        self.assertEqual(lines[lines.index(named[0]):lines.index(named[0]) + 3], named)
        self.assertEqual(self.ci_record().read_text(encoding="utf-8"),
                         "".join(f"{line}\n" for line in named))
        log = pathlib.Path(out.split("; output in ", 1)[1].splitlines()[0])
        self.assertIn("\n".join(named), log.read_text(encoding="utf-8"))
        self.assertTrue((self.staging / "SHA256SUMS").exists())
        self.assertEqual(lines[-1], f"jig release: {PROJECT} {LINE}.0 is prepared: {head}, "
                                    f"with CI not green (--no-ci-block)")

    def test_with_no_ci_block_a_run_that_could_not_start_passes_and_a_rerun_drops_its_record(self):
        # The only run of the release commit completed with startup_failure and no job.
        # With --no-ci-block prepare passes with the line of that run and writes the
        # record. A rerun without the option fails at the step of CI, and the record of
        # the first run is gone.
        self.api.runs = [{"id": 11, "status": "completed", "conclusion": "startup_failure"}]
        self.api.jobs = {11: []}
        code, out, _ = result = self.prepare(options=("--no-ci-block",))
        self.assertEqual(code, 0, result)
        head = self.origin_head()
        self.assertIn(f"jig release: CI run 11 of {head}: completed, conclusion "
                      f"startup_failure\n", out)
        self.assertTrue(self.ci_record().exists())
        self.assert_failed_at(self.prepare(), release.STEPS[1], "cannot turn green")
        self.assertFalse(self.ci_record().exists())

    def test_with_no_ci_block_a_proof_that_fails_still_fails_and_names_no_run(self):
        # CI failed and the product's check fails in the clean clone: with --no-ci-block
        # prepare fails at the clean-clone proof, prints no line of a run, and writes no
        # record.
        self.api.runs = [{"id": 11, "status": "completed", "conclusion": "failure"}]
        self.api.jobs = {11: [FAILED_JOB]}
        self.change_product({"break-check": ""})
        code, out, err = result = self.finish(self.start_prepare(("--no-ci-block",)))
        self.assert_failed_at(result, "the clean-clone proof", "make check exited")
        self.assertNotIn("CI run", out)
        self.assertFalse(self.ci_record().exists())
        self.assert_only_the_lock_file()

    def test_with_no_ci_block_an_api_that_does_not_answer_still_fails_the_step_of_ci(self):
        self.api.status = 503
        result = self.finish(self.start_prepare(("--no-ci-block",)))
        self.assert_failed_at(result, "CI green on the release commit", "ci-green exited 2")
        self.assertFalse(self.ci_record().exists())

    def test_with_no_ci_block_runs_that_cannot_be_read_after_the_wait_fail_the_step_of_ci(self):
        # The API answers the wait, which ends not green on a failed job, and then
        # refuses every read of the runs, so prepare cannot name them: it fails at the
        # step of CI with the line that says so, after the proof, and writes no record.
        self.api.runs = [{"id": 11, "status": "completed", "conclusion": "failure"}]
        self.api.jobs = {11: [FAILED_JOB]}
        self.api.jobs_read = False
        self.api.RequestHandlerClass = RunsRefusedAfterJobsHandler
        result = self.finish(self.start_prepare(("--no-ci-block",)))
        self.assert_failed_at(result, "CI green on the release commit",
                              f"the runs of {self.origin_head()} could not be read: ")
        self.assertIn("jig release: prepare 3/7: the clean-clone proof\n", result[1])
        self.assertFalse(self.ci_record().exists())

    def test_with_no_ci_block_a_green_run_writes_no_record_and_a_red_ci_green_row_goes_on(self):
        # CI is green, and checks.tsv has a row ci-green that exits 1. With --no-ci-block
        # the step of the rows passes with the line of that row, no record is written,
        # and the last line is that of a green release.
        self.api.jobs = {11: [SUCCESS]}
        self.add_rows(f"ci-green\tfalse\t{ACCOUNT}\t60")
        code, out, _ = result = self.prepare(options=("--no-ci-block",))
        self.assertEqual(code, 0, result)
        lines = out.splitlines()
        self.assertIn("jig release: the row ci-green: not green; the release goes on "
                      "(--no-ci-block)", lines)
        self.assertNotIn("CI not green", out)
        self.assertFalse(self.ci_record().exists())
        self.assertEqual(lines[-1], f"jig release: {PROJECT} {LINE}.0 is prepared: "
                                    f"{self.origin_head()}, files in {self.staging}")

    def test_a_second_no_ci_block_and_one_with_skip_check_ci_green_are_refused_at_once(self):
        # Each is refused with exit 1 and one line before the first step: the line,
        # the origin and the record of an earlier run stay as they were.
        self.ci_record().parent.mkdir(parents=True)
        self.ci_record().write_text("an earlier result\n", encoding="utf-8")
        before = self.origin_head()
        for options, line in (
                (("--no-ci-block", "--no-ci-block"),
                 "jig release: refused: no-ci-block: given more than once; it takes no value"),
                (("--no-ci-block", "--skip-check", "ci-green"),
                 "jig release: --no-ci-block already covers the row ci-green; give no "
                 "--skip-check ci-green")):
            with self.subTest(options=options):
                result = run([RELEASE, PROJECT, "prepare", "--entry", self.entry, "--trailer",
                              TRAILER, *options], env=self.tmux_env(), cwd=self.dev)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (1, "", f"{line}\n"))
        self.assertEqual(self.origin_head(), before)
        self.assertEqual(self.ci_record().read_text(encoding="utf-8"), "an earlier result\n")


class RunsRefusedAfterJobsHandler(FakeApiHandler):
    """The fake API, except that once it has answered a read of jobs, it refuses every
    read of the runs of a commit.

    ci-green reads the runs and then their jobs, and ends at a failed job, so a read of
    the runs after that is the one that prepare makes to name them.
    """

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path.endswith("/actions/runs") and self.server.jobs_read:
            self.send_error(503)
            return
        if path.endswith("/jobs"):
            self.server.jobs_read = True
        super().do_GET()


# A process that holds the lock of a prepare that runs: it takes flock on the file that
# its argument names, writes its process ID there as prepare does, says "locked", and
# waits until the test ends it.
HOLD_LOCK = """\
import fcntl, os, sys, time
descriptor = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(descriptor, fcntl.LOCK_EX)
os.ftruncate(descriptor, 0)
os.write(descriptor, f"{os.getpid()}\\n".encode())
print("locked", flush=True)
time.sleep(600)
"""


class PrepareLockTest(ReleaseCase):
    """Two runs of prepare of one project never use the build folder at the same time."""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "scratch-from-tmpdir"
        self.extra_env = {"TMPDIR": str(self.root)}
        self.lock = self.root / f"jig-build-{PROJECT}.lock"
        self.build = self.root / f"jig-build-{PROJECT}"

    def hold_lock(self):
        self.root.mkdir(mode=0o700, exist_ok=True)
        holder = subprocess.Popen([sys.executable, "-c", HOLD_LOCK, str(self.lock)],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline(), "locked\n")
        return holder

    def direct(self, *options):
        """Run prepare outside tmux, for a refusal that comes before any step."""
        return run([RELEASE, PROJECT, "prepare", "--entry", self.entry, "--trailer", TRAILER,
                    *options], env=self.tmux_env(), cwd=self.dev)

    def test_a_run_while_another_holds_the_lock_refuses_and_changes_nothing(self):
        # A process holds the lock and its file names it: prepare exits 1 with the one
        # line that names that process and the build folder, before its first step, so
        # origin gets no release commit and no build folder is made.
        holder = self.hold_lock()
        before = self.origin_head()
        result = self.direct()
        self.assertEqual(result.returncode, 1, result)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr.splitlines(), [
            f"jig release: another prepare of {PROJECT} runs (pid {holder.pid}) "
            f"and uses {self.build}"])
        self.assertEqual(self.origin_head(), before)
        self.assertFalse(self.build.exists())

    def test_a_run_that_the_lock_refuses_writes_no_log(self):
        # A process holds the lock: prepare refuses before its first step, and the
        # release folder of the project holds no log of a run.
        self.hold_lock()
        result = self.direct()
        self.assertEqual(result.returncode, 1, result)
        releases = self.home / "ws" / "reviews" / PROJECT / "release"
        self.assertEqual(sorted(releases.glob("*-prepare*")), [])

    def test_a_lock_file_that_no_process_holds_does_not_stop_a_run(self):
        # The lock file of a run that ended names its old process: prepare takes the
        # lock, passes, and leaves its own process ID in the file in place of the old one.
        self.root.mkdir(mode=0o700)
        self.lock.write_text("4194999\n", encoding="utf-8")
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        pid = self.lock.read_text(encoding="utf-8").strip()
        self.assertTrue(pid.isdigit(), pid)
        self.assertNotEqual(pid, "4194999")

    def test_a_lock_file_that_cannot_be_made_fails_before_the_first_step(self):
        # The scratch root would be inside a plain file, so neither it nor the lock file
        # can be made: prepare exits 1 with one line that names the lock file, before any
        # step, and origin gets no release commit.
        blocker = self.tmp / "a-plain-file"
        blocker.write_text("x\n", encoding="utf-8")
        root = blocker / "root"
        self.extra_env = {"TMPDIR": str(root)}
        before = self.origin_head()
        result = self.direct()
        self.assertEqual(result.returncode, 1, result)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr.splitlines(), [
            f"jig release: cannot lock {root / f'jig-build-{PROJECT}.lock'}: Not a directory"])
        self.assertEqual(self.origin_head(), before)

    def test_no_command_of_a_step_holds_the_lock_and_a_daemon_it_starts_keeps_none(self):
        # The product's check in the clean clone lists the descriptors that it holds,
        # and starts a daemon in a session of its own, as a compile can start the
        # sccache server of the account. The list does not name the lock file, and once
        # prepare has passed, with the daemon still running, the lock is free to take.
        listing = self.tmp / "descriptors"
        daemon = self.tmp / "daemon"
        line = (f"\tif [ -e .git ]; then ls -l /proc/self/fd/ > {listing}; "
                f"setsid sleep 600 < /dev/null > /dev/null 2>&1 & echo $$! > {daemon}; fi\n")
        self.change_product({"Makefile": MAKEFILE.replace("check:\n", "check:\n" + line, 1)})
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        pid = int(daemon.read_text(encoding="utf-8"))
        self.addCleanup(lambda: process_runs(pid) and os.kill(pid, signal.SIGKILL))
        self.assertTrue(process_runs(pid))
        listed = listing.read_text(encoding="utf-8")
        self.assertIn("/proc/", listed)
        self.assertNotIn(str(self.lock), listed)
        descriptor = os.open(self.lock, os.O_RDWR)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_wrong_skip_check_name_is_refused_before_the_lock_is_asked(self):
        # Another run holds the lock, and the option names no row: the refusal of the
        # option comes first, so the caller learns of the typo, not of the other run.
        self.hold_lock()
        result = self.direct("--skip-check", "no-such-row")
        self.assertEqual(result.returncode, 1, result)
        self.assertEqual(len(result.stderr.splitlines()), 1, result)
        self.assertIn("has no row no-such-row", result.stderr)


class FixtureSccacheTest(TempTestCase):
    """The fixture sccache that the tests of the compile cache use as RUSTC_WRAPPER."""

    def test_the_server_listens_on_a_socket_path_longer_than_a_unix_socket_path_may_be(self):
        # SCCACHE_SERVER_UDS names cache.sock in a folder so deep that the whole path is
        # past the 107 bytes that a Unix socket path holds, as a build folder under the
        # TMPDIR of a release's clean clone is. The server starts, a client reaches it
        # at that socket, and the stop ends it.
        folder = self.tmp / ("d" * 120)
        folder.mkdir()
        path = folder / "cache.sock"
        self.assertGreaterEqual(len(str(path).encode()), 120)
        log = self.tmp / "sccache.log"
        env = self.env(FIXTURE_SCCACHE_LOG=str(log), SCCACHE_SERVER_UDS=str(path))
        self.addCleanup(self.end_server, log)
        started = run([str(FIXTURE_SCCACHE), "--start-server"], env=env)
        self.assertEqual(started.returncode, 0, started)
        # The client too must reach the socket by a short path: the folder, opened, is
        # /proc/self/fd/<n>.
        descriptor = os.open(folder, os.O_PATH)
        self.addCleanup(os.close, descriptor)
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(f"/proc/self/fd/{descriptor}/cache.sock")
        stopped = run([str(FIXTURE_SCCACHE), "--stop-server"], env=env)
        self.assertEqual(stopped.returncode, 0, stopped)
        calls = [json.loads(line)["call"] for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertIn("server-ended", calls)

    def end_server(self, log):
        # A server that the test could not stop must not outlive it.
        pid_file = log.with_name(log.name + ".server")
        if pid_file.exists():
            pid = int(pid_file.read_text(encoding="utf-8"))
            if process_runs(pid):
                os.kill(pid, signal.SIGKILL)


class PrepareCompileCacheTest(ReleaseCase):
    """With sccache as RUSTC_WRAPPER, the offline build runs a cache server of its own.

    RUSTC_WRAPPER names the fixture sccache, which records each call. The product's
    check records, in each make of the offline build, the variables of the cache that it
    sees, its namespace and its working folder, six lines for each make.
    """

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "scratch-from-tmpdir"
        self.build = self.root / f"jig-build-{PROJECT}"
        self.extra_env = {"TMPDIR": str(self.root), "RUSTC_WRAPPER": str(self.bin / "sccache")}
        self.seen_clone = self.tmp / "seen-clone"
        self.seen = self.tmp / "seen-offline"

    def offline_check(self, *commands):
        """Give the product a check that records what each make sees, then runs commands.

        In the unpacked archive, the commands decide whether the check passes.
        """
        record = (f"printf '%s\\n' \"$$RUSTC_WRAPPER\" \"$$SCCACHE_SERVER_UDS\" "
                  f"\"$$SCCACHE_IDLE_TIMEOUT\" \"$$SCCACHE_NO_DAEMON\" "
                  f"\"$$FIXTURE_NAMESPACE\" \"$$PWD\" >> {self.seen}")
        offline = " && ".join(['test -z "$$LINT_TERMS"', record, *commands])
        makefile = MAKEFILE.replace(
            '\telse test -z "$$LINT_TERMS" && test -z "$$RUSTC_WRAPPER"; fi\n',
            f"\telse {offline}; fi\n", 1).replace(
            'then test -r "$$LINT_TERMS"; \\\n',
            f'then test -r "$$LINT_TERMS" && printf \'%s\\n\' "$$RUSTC_WRAPPER" '
            f'> {self.seen_clone}; \\\n', 1)
        self.assertNotEqual(makefile, MAKEFILE)
        self.change_product({"Makefile": makefile})

    def makes(self):
        """Return what each make of the offline build saw, in order, as dicts."""
        lines = self.seen.read_text(encoding="utf-8").splitlines()
        names = ("wrapper", "socket", "idle", "no_daemon", "namespace", "folder")
        return [dict(zip(names, lines[at:at + 6])) for at in range(0, len(lines), 6)]

    def calls(self):
        return [json.loads(line) for line in
                self.sccache_log.read_text(encoding="utf-8").splitlines()]

    def test_a_check_that_fails_in_the_clone_fails_the_step_with_no_run_without_the_cache(self):
        # The product's check fails in the clean clone and records each of its runs
        # there with the wrapper that it sees: the step fails at that first run, with
        # sccache as its wrapper, and with no line of the fallback and no second run.
        runs = self.tmp / "clone-checks"
        line = f"\tif [ -e .git ]; then printf '%s\\n' \"$$RUSTC_WRAPPER\" >> {runs}; fi\n"
        self.change_product({"Makefile": MAKEFILE.replace("check:\n", "check:\n" + line, 1),
                             "break-check": ""})
        code, out, err = result = self.prepare()
        self.assert_failed_at(result, "the clean-clone proof", "make check exited")
        self.assertNotIn("compile cache", out + err)
        self.assertEqual(runs.read_text(encoding="utf-8").splitlines(),
                         [str(self.bin / "sccache")])

    def test_the_offline_build_runs_through_a_server_of_its_own_in_its_namespace(self):
        # The server starts, make runs with the wrapper and the socket cache.sock in the
        # build folder, and the server is stopped, all in one namespace; the server
        # stays in the process group of that namespace command, with the idle time of
        # 60 s, and prepare passes with no line about the cache. The builds in the clone
        # keep the wrapper of the caller.
        self.offline_check()
        code, out, err = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assertNotIn("compile cache", out + err)
        socket_path = str(self.build / "cache.sock")
        [make] = self.makes()
        self.assertEqual(make["wrapper"], str(self.bin / "sccache"))
        self.assertEqual((make["socket"], make["idle"], make["no_daemon"]),
                         (socket_path, "60", "1"))
        self.assertEqual(make["folder"], str(self.build / "offline" / "source"))
        calls = self.calls()
        self.assertEqual([call["call"] for call in calls],
                         ["start-server", "server", "stop-server", "server-ended"])
        namespace = make["namespace"]
        self.assertTrue(namespace.isdigit(), make)
        for call in calls:
            self.assertEqual(call["FIXTURE_NAMESPACE"], namespace, call)
            self.assertEqual(call["SCCACHE_SERVER_UDS"], socket_path, call)
            self.assertEqual(call["SCCACHE_IDLE_TIMEOUT"], "60", call)
        self.assertEqual(calls[1]["pgid"], int(namespace))
        self.assertEqual(self.seen_clone.read_text(encoding="utf-8"),
                         f"{self.bin / 'sccache'}\n")
        self.assertEqual(list(self.root.iterdir()), [self.root / f"jig-build-{PROJECT}.lock"])

    def test_a_server_that_does_not_start_gives_its_line_and_a_build_without_the_wrapper(self):
        # The fixture refuses to start a server: prepare prints the line with the reason
        # that sccache gave, runs make once in the namespace without the wrapper, and
        # passes.
        self.extra_env["FIXTURE_SCCACHE_MODE"] = "no-start"
        self.offline_check()
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assertIn("jig release: offline build without the compile cache: sccache: error: "
                      "Server startup failed: the fixture refuses to start\n", out)
        [make] = self.makes()
        self.assertEqual(make["wrapper"], "")
        self.assertTrue(make["namespace"].isdigit(), make)
        self.assertEqual([call["call"] for call in self.calls()], ["start-server"])

    def test_a_server_with_no_socket_after_10_s_counts_as_not_started(self):
        # The fixture start never makes the socket and never returns: after 10 s
        # prepare prints the line that names the missing socket, ends the hanging start,
        # builds without the wrapper, and passes.
        self.extra_env["FIXTURE_SCCACHE_MODE"] = "hang"
        self.offline_check()
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assertIn(f"jig release: offline build without the compile cache: no socket "
                      f"{self.build / 'cache.sock'} after 10 s\n", out)
        self.assertEqual([make["wrapper"] for make in self.makes()], [""])
        [start] = self.calls()
        self.assertFalse(process_runs(start["pid"]))

    def test_a_make_that_fails_only_with_the_wrapper_is_built_again_without_it(self):
        # The check fails when it sees a wrapper, and leaves a file in the unpacked
        # archive. prepare stops the server, prints the line of the fallback, unpacks
        # the archive again, so the second make finds no such file, runs it without
        # the wrapper, and passes.
        self.offline_check('test ! -e left-by-the-cached-build',
                           '{ test -z "$$RUSTC_WRAPPER" || '
                           '{ touch left-by-the-cached-build; false; }; }')
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assertIn("jig release: offline build failed with the compile cache; "
                      "again without it\n", out)
        self.assertNotIn("without the compile cache:", out)
        makes = self.makes()
        self.assertEqual([make["wrapper"] for make in makes], [str(self.bin / "sccache"), ""])
        self.assertEqual({make["folder"] for make in makes},
                         {str(self.build / "offline" / "source")})
        self.assertEqual([call["call"] for call in self.calls()],
                         ["start-server", "server", "stop-server", "server-ended"])

    def test_a_make_that_fails_with_and_without_the_wrapper_fails_the_step(self):
        # The check fails in the unpacked archive in any case: the build without the
        # cache decides, and prepare fails at the clean-clone proof.
        self.offline_check("false")
        result = self.prepare()
        self.assert_failed_at(result, "the clean-clone proof", "unshare -rn make exited")
        self.assertIn("again without it", result[1])
        self.assertEqual(len(self.makes()), 2)

    def test_a_stop_that_fails_does_not_fail_the_step_and_leaves_no_server(self):
        # The fixture does not stop its server: prepare still passes, and ends the server
        # that is left in the process group of the namespace before the step goes on.
        self.extra_env["FIXTURE_SCCACHE_MODE"] = "stop-fails"
        self.offline_check()
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assertNotIn("compile cache", out)
        calls = self.calls()
        self.assertEqual([call["call"] for call in calls],
                         ["start-server", "server", "stop-server", "server-ended"])
        self.assertFalse(process_runs(calls[1]["pid"]))

    def test_sigterm_during_the_cached_build_ends_the_server_and_leaves_no_folder(self):
        # The check of the offline build starts a long sleep and waits for it while the
        # server runs. SIGTERM to prepare: the server and the sleep are gone, the build
        # folder is gone, and prepare names the step and exits 1.
        sleeper = self.tmp / "sleeper"
        self.offline_check(f"{{ sleep 60 & echo $$! > {sleeper}.part; "
                           f"mv {sleeper}.part {sleeper}; wait; }}")
        process = subprocess.Popen(
            [str(RELEASE), PROJECT, "prepare", "--entry", str(self.entry), "--trailer",
             TRAILER], env=self.tmux_env(), cwd=self.dev, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        wait_for(lambda: sleeper.exists() or process.poll() is not None)
        self.assertTrue(sleeper.exists(), "the offline build did not start")
        sleep_pid = int(sleeper.read_text(encoding="utf-8"))
        server = [call for call in self.calls() if call["call"] == "server"][0]["pid"]
        for pid in (sleep_pid, server):
            self.addCleanup(lambda pid=pid: process_runs(pid) and os.kill(pid, signal.SIGKILL))
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=LIMIT)
        self.assertEqual(process.returncode, 1, (out, err))
        self.assertEqual(err.splitlines(), [
            "jig release: prepare failed at the clean-clone proof: stopped by SIGTERM"])
        self.assertFalse(process_runs(server))
        self.assertFalse(process_runs(sleep_pid))
        self.assertEqual(list(self.root.iterdir()), [self.root / f"jig-build-{PROJECT}.lock"])


def process_runs(pid):
    """Say whether the process pid still runs: a zombie or no process does not."""
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


class PrepareTwoImplementersTest(ReleaseCase):
    """IMPL_ACCOUNT names two implementer accounts: another one, then the account of the tests."""

    def setUp(self):
        super().setUp()
        write_conf_file(self.home, self.project, self.dev, LINE,
                        IMPL_ACCOUNT=f"{SECOND_IMPLEMENTER} {ACCOUNT}")
        self.add_rows(f"second\techo the second implementer row ran\t{SECOND_IMPLEMENTER}\t60")

    def exit_file(self, name):
        return self.home / "ws" / "reviews" / PROJECT / f"r{self.runs}-{name}.exit"

    def test_prepare_runs_the_rows_of_both_implementers_and_reads_no_copy_of_them(self):
        # No copy of an exit file exists for the row of the other implementer account:
        # prepare passes all the same, having run that row itself beside the row of the
        # account of the tests, and the recompute row of a third account keeps its copy.
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        self.assertEqual(first_line(self.exit_file("passes")), "0")
        self.assertEqual(first_line(self.exit_file("second")), "0")
        copies = sorted(path.name for path in (self.srv / "checks" / PROJECT).iterdir())
        self.assertEqual(copies, ["recompute.exit"])

    def test_a_row_of_a_third_account_still_needs_its_copy(self):
        # The copy of the recompute row, whose account neither key names, is missing:
        # prepare fails at the rows and names that row, before it runs any of them.
        (self.srv / "checks" / PROJECT / "recompute.exit").unlink()
        self.assert_failed_at(self.prepare(), "the rows of checks.tsv",
                              f"the row recompute of the account {OTHER_ACCOUNT}")
        self.assertFalse(self.exit_file("second").exists())


class PrepareSkipCheckTest(ReleaseCase):
    """--skip-check leaves out one row of checks.tsv that fails on a fault of a test."""

    def setUp(self):
        super().setUp()
        # A row of the implementer account that always fails stands for a flaky test.
        rows = (self.dev / "checks.tsv").read_text(encoding="utf-8")
        self.write_files(self.dev, {"checks.tsv": rows + f"flaky\tfalse\t{ACCOUNT}\t60\n"})
        self.commit(self.dev, "Add a failing row")
        self.git("-C", self.dev, "push", "-q", "origin", LINE)
        self.write_copy("recompute", "0", self.dev_head())

    def release_subjects(self):
        log = self.git("--git-dir", self.origin, "log", "--format=%s", LINE)
        return [line for line in log.splitlines() if line == f"Release {LINE}.0"]

    def direct(self, *options):
        """Run prepare outside tmux, for a refusal that comes before any step."""
        return run([RELEASE, PROJECT, "prepare", "--entry", self.entry, "--trailer", TRAILER,
                    *options], env=self.tmux_env(), cwd=self.dev)

    def test_a_rerun_with_the_option_skips_the_failing_row_on_the_same_release_commit(self):
        # The row flaky fails, so prepare fails at the rows. The rerun with the same
        # entry file and --skip-check flaky passes on the same release commit, says
        # that it skipped the row, still runs the row passes, and names the skip on its
        # last line.
        self.assert_failed_at(self.prepare(), "the rows of checks.tsv", "the row flaky exited 1")
        head = self.origin_head()
        code, out, _ = result = self.prepare(options=("--skip-check", "flaky"))
        self.assertEqual(code, 0, result)
        self.assertEqual(self.origin_head(), head)
        self.assertEqual(len(self.release_subjects()), 1)
        lines = out.splitlines()
        self.assertIn("jig release: skipped the row flaky (--skip-check)", lines)
        self.assertEqual(lines[-1], f"jig release: {PROJECT} {LINE}.0 is prepared: {head}, "
                                    f"with the row flaky skipped")
        reviews = self.home / "ws" / "reviews" / PROJECT
        self.assertEqual(first_line(reviews / f"r{self.runs}-passes.exit"), "0")
        self.assertFalse((reviews / f"r{self.runs}-flaky.exit").exists())
        self.assertTrue((self.staging / "SHA256SUMS").exists())

    def test_a_row_of_another_account_is_skipped_without_its_exit_file(self):
        # The copy of the exit file of recompute holds 1, which stops a release, and
        # flaky is gone from checks.tsv: with --skip-check recompute, prepare passes.
        self.write_files(self.dev, {"checks.tsv": "\n".join([
            "name\tcommand\taccount\tcap_seconds", f"passes\techo fine\t{ACCOUNT}\t60",
            f"recompute\tjig recompute {PROJECT} testdata\t{OTHER_ACCOUNT}\t600"]) + "\n"})
        self.commit(self.dev, "Drop the failing row")
        self.git("-C", self.dev, "push", "-q", "origin", LINE)
        self.write_copy("recompute", "1", self.dev_head())
        code, out, _ = result = self.prepare(options=("--skip-check", "recompute"))
        self.assertEqual(code, 0, result)
        self.assertIn("jig release: skipped the row recompute (--skip-check)", out.splitlines())

    def test_a_name_that_is_no_row_is_refused_before_the_first_step(self):
        before = self.origin_head()
        result = self.direct("--skip-check", "flakey")
        self.assertEqual(result.returncode, 1, result)
        self.assertEqual(result.stdout, "")
        self.assertEqual(len(result.stderr.splitlines()), 1, result)
        self.assertIn("has no row flakey", result.stderr)
        self.assertEqual(self.origin_head(), before)

    def test_a_second_skip_check_is_refused_before_the_first_step(self):
        before = self.origin_head()
        result = self.direct("--skip-check", "flaky", "--skip-check", "passes")
        self.assertEqual(result.returncode, 1, result)
        self.assertEqual(result.stdout, "")
        self.assertEqual(len(result.stderr.splitlines()), 1, result)
        self.assertIn("more than once", result.stderr)
        self.assertEqual(self.origin_head(), before)

    def test_with_the_option_a_clean_clone_proof_that_fails_still_fails_prepare(self):
        self.change_product({"break-check": "x\n"})
        result = self.prepare(options=("--skip-check", "flaky"))
        self.assert_failed_at(result, "the clean-clone proof", "make check exited")


class PrepareCoveredRowTest(ReleaseCase):
    """The row of the product's make check is covered by the clean-clone proof.

    The row covered has exactly that command; the row fast has another target, which
    marks that it ran. Run in the product clone, the covered command would fail, because
    the check there needs a private terms file that prepare gives only the clean clone.
    """

    def setUp(self):
        super().setUp()
        self.fast = self.tmp / "check-fast-ran"
        self.change_product({"Makefile": MAKEFILE + f"check-fast:\n\ttouch {self.fast}\n"})
        self.add_rows(f"covered\tmake -C ../{PROJECT} check\t{ACCOUNT}\t60",
                      f"fast\tmake -C ../{PROJECT} check-fast\t{ACCOUNT}\t60")
        self.reviews = self.home / "ws" / "reviews" / PROJECT

    def test_the_make_check_row_gets_its_line_and_no_exit_file_and_check_fast_runs(self):
        # prepare passes, prints the line of the covered row with the release commit,
        # writes no exit file for that row, and runs the row fast through jig run-check.
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        self.assertIn(f"jig release: the row covered: covered by the clean-clone proof of "
                      f"{self.origin_head()}\n", out)
        self.assertFalse((self.reviews / f"r{self.runs}-covered.exit").exists())
        self.assertEqual(first_line(self.reviews / f"r{self.runs}-fast.exit"), "0")
        self.assertTrue(self.fast.exists())

    def test_skip_check_of_the_covered_row_gives_the_line_of_a_skipped_row(self):
        # --skip-check names the covered row: it gets the line of a skipped row and
        # not the line of a covered row, and prepare passes.
        code, out, _ = result = self.prepare(options=("--skip-check", "covered"))
        self.assertEqual(code, 0, result)
        self.assertIn("jig release: skipped the row covered (--skip-check)\n", out)
        self.assertNotIn("covered by the clean-clone proof", out)


# A make that notes the folder and the words of each call, one call a line, with a tab
# before each word. A call with -C stands for a row of checks.tsv: it makes nothing and
# exits 0. Any other call is the version bump, the clean-clone proof or the offline
# build, which go on to the real make, so that prepare can pass and reach the rows.
NOTING_MAKE = """\
#!/bin/sh
{{ printf '%s' "$(pwd)"; for word in "$@"; do printf '\\t%s' "$word"; done; \
printf '\\n'; }} >> {notes}
if [ "$1" = -C ]; then exit 0; fi
exec {make} "$@"
"""


class PrepareProofTargetRowsTest(ReleaseCase):
    """Rows that only make targets of the clean-clone proof are covered by the proof.

    The fixture project is named p, so the rows name the product clone ../p, and the
    make on the PATH is the one that NOTING_MAKE holds.
    """

    project = "p"

    def setUp(self):
        super().setUp()
        self.notes = self.tmp / "make-notes"
        noting = self.bin / "make"
        noting.write_text(NOTING_MAKE.format(notes=shlex.quote(str(self.notes)),
                                             make=shlex.quote(shutil.which("make"))),
                          encoding="utf-8")
        noting.chmod(0o755)
        self.add_rows(f"check-row\tmake -C ../p check\t{ACCOUNT}\t60",
                      f"package-row\tmake -C ../p package package-check\t{ACCOUNT}\t60",
                      f"flatpak-row\tmake -C ../p flatpak\t{ACCOUNT}\t60",
                      f"version-row\tmake -C ../p package VERSION=1\t{ACCOUNT}\t60",
                      f"sway-row\tmake -C ../p sway-check\t{ACCOUNT}\t60",
                      f"env-check-row\tenv A=1 make -C ../p check\t{ACCOUNT}\t60",
                      f"env-flatpak-row\tenv A=1 make -C ../p flatpak\t{ACCOUNT}\t60")
        self.reviews = self.home / "ws" / "reviews" / self.project

    def calls(self):
        """Return the noted calls of make, each as its folder and then its words."""
        return [line.split("\t") for line in
                self.notes.read_text(encoding="utf-8").splitlines()]

    def test_rows_of_proof_targets_are_covered_and_rows_of_other_words_run_once(self):
        # Seven rows of the implementer account: make check, make package package-check
        # and make check after env A=1 get the covered line, no exit file and no call of
        # make. A target the proof does not make, alone and after env A=1, a variable
        # after make, and another target each run once through jig run-check, with an
        # exit file. The proof makes its three calls in the clone in the order check,
        # package package-check, source-archive.
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 0, result)
        for name in ("check-row", "package-row", "env-check-row"):
            self.assertIn(f"jig release: the row {name}: covered by the clean-clone proof "
                          f"of {self.origin_head()}\n", out)
            self.assertFalse((self.reviews / f"r{self.runs}-{name}.exit").exists())
        for name in ("flatpak-row", "version-row", "sway-row", "env-flatpak-row"):
            self.assertNotIn(f"the row {name}: covered", out)
            self.assertEqual(first_line(self.reviews / f"r{self.runs}-{name}.exit"), "0")
        rows = [words[1:] for words in self.calls() if words[1:2] == ["-C"]]
        self.assertEqual(rows, [["-C", "../p", "flatpak"],
                                ["-C", "../p", "package", "VERSION=1"],
                                ["-C", "../p", "sway-check"],
                                ["-C", "../p", "flatpak"]])
        proof = [words[1:] for words in self.calls() if pathlib.Path(words[0]).name == "clone"]
        self.assertEqual(proof, [["check"], ["package", "package-check"], ["source-archive"]])


class CoveredByProofTest(unittest.TestCase):
    """How the step of the rows reads the command of a row as words, for the project p."""

    def test_spaces_a_repeat_and_another_order_are_covered_but_other_words_are_not(self):
        # Two spaces, a target named twice and the targets in another order are still
        # make -C ../p with targets of the proof. No target, an option, the folder with
        # a slash and a quoted target are other words, which the proof did not run.
        for command in ("make -C ../p  check", "make -C ../p check check",
                        "make -C ../p package-check package"):
            with self.subTest(command=command):
                self.assertTrue(release.covered_by_proof(command, "p"))
        for command in ("make -C ../p", "make -k -C ../p check", "make -C ../p/ check",
                        "make -C ../p 'check'"):
            with self.subTest(command=command):
                self.assertFalse(release.covered_by_proof(command, "p"))

    def test_env_with_variables_before_make_is_covered(self):
        # One variable, two, one with an empty value and one whose value holds $ or =
        # stand between env and a command that the proof covers.
        for command in ("env A=1 make -C ../p check",
                        "env A=1 B_2=/x/y make -C ../p package package-check",
                        "env A= make -C ../p check", "env A=$X make -C ../p check",
                        "env A=b=c make -C ../p check"):
            with self.subTest(command=command):
                self.assertTrue(release.covered_by_proof(command, "p"))

    def test_other_words_around_env_are_not_covered(self):
        # An option of env, env with no variable, a variable with no env before it, a
        # name that starts with a digit, a target the proof does not make, no target, and
        # a variable after make: each may do something that the proof did not.
        for command in ("env -i A=1 make -C ../p check", "env A=1 -u B make -C ../p check",
                        "env make -C ../p check", "A=1 make -C ../p check",
                        "env 1A=1 make -C ../p check", "env A=1;true make -C ../p check",
                        "env A=1 make -C ../p flatpak", "env A=1 make -C ../p",
                        "env A=1 make -C ../p check B=1"):
            with self.subTest(command=command):
                self.assertFalse(release.covered_by_proof(command, "p"))

    def test_a_value_with_a_character_that_the_shell_reads_is_not_covered(self):
        # In the shell each of these characters can start another command, redirect a
        # file or join two words, so the words of the row do not show what runs.
        for character in ";&|<>()`\\'\"":
            with self.subTest(character=character):
                self.assertFalse(release.covered_by_proof(
                    f"env A=1{character}2 make -C ../p check", "p"))

    def test_the_targets_come_from_the_make_calls_of_the_proof(self):
        # With a proof that makes check and flatpak only, make -C ../p flatpak is
        # covered and make -C ../p package is not, so no second list of targets can
        # drift apart from the calls of the proof.
        with mock.patch.object(release, "PROOF_MAKE_CALLS", (("check",), ("flatpak",))):
            self.assertTrue(release.covered_by_proof("make -C ../p flatpak", "p"))
            self.assertFalse(release.covered_by_proof("make -C ../p package", "p"))


# The line of the time and the load in the log of prepare, as date -Iseconds writes the
# time.
STAMP = (r"# [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}:[0-9]{2} "
         r"load ([0-9]+\.[0-9]+ [0-9]+\.[0-9]+ [0-9]+\.[0-9]+|unknown)")


class PrepareLogTest(ReleaseCase):
    """Each run of prepare keeps its own log, with the time and the load of the host."""

    def assert_stamped(self, log, steps, end):
        """log has a line of the time and the load before each step and command, and at its end."""
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertRegex(lines[-1], f"^{STAMP} {re.escape(end)}$")
        marked = [at for at, line in enumerate(lines)
                  if line.startswith("$ ") or line.startswith("jig release: prepare ")]
        self.assertEqual(sum(lines[at].startswith("jig release: prepare ") for at in marked),
                         steps)
        for at in marked:
            self.assertRegex(lines[at - 1], f"^{STAMP}$", lines[at])

    def test_two_runs_of_one_version_keep_two_logs_with_the_time_and_the_load(self):
        # The first run fails at a row that fails while a file exists; the file goes and
        # the second run passes. The logs -1 and -2 exist, the second run names its own,
        # the first log is as the first run left it, and each has its lines of the time
        # and the load, the last with the outcome of its run.
        failing = self.tmp / "fail-the-row"
        failing.touch()
        self.add_rows(f"flaky\ttest ! -e {failing}\t{ACCOUNT}\t60")
        releases = self.home / "ws" / "reviews" / PROJECT / "release"
        first = self.prepare()
        self.assertEqual(first[0], 1, first)
        log1 = releases / f"{LINE}.0-prepare-1.txt"
        text1 = log1.read_text(encoding="utf-8")
        self.assertIn(f"; output in {log1}\n", first[1])
        failing.unlink()
        code, out, _ = second = self.prepare()
        self.assertEqual(code, 0, second)
        log2 = releases / f"{LINE}.0-prepare-2.txt"
        self.assertIn(f"; output in {log2}\n", out)
        self.assertEqual(log1.read_text(encoding="utf-8"), text1)
        self.assert_stamped(log1, 6, "failed at the rows of checks.tsv")
        self.assert_stamped(log2, 7, "passed")

    def test_the_last_line_of_the_log_of_a_failed_run_names_the_step_on_that_line(self):
        # The product's check fails in the clean clone: the run fails at that step, and
        # the last line of its log is the line of the time and the load that ends with
        # "failed at" and the name of the step, as the terminal gives it.
        self.change_product({"break-check": "x\n"})
        code, out, _ = result = self.prepare()
        self.assertEqual(code, 1, result)
        log = pathlib.Path(out.split("; output in ", 1)[1].splitlines()[0])
        last = log.read_text(encoding="utf-8").splitlines()[-1]
        self.assertRegex(last, f"^{STAMP} failed at the clean-clone proof$")


class TimeAndLoadTest(TempTestCase):
    def test_the_line_holds_the_three_load_averages(self):
        # A load file in the form of /proc/loadavg gives its first three fields.
        path = self.tmp / "loadavg"
        path.write_text("0.52 0.58 0.59 1/1013 4321\n", encoding="ascii")
        line = release.time_and_load(path)
        self.assertRegex(line, f"^{STAMP}$")
        self.assertTrue(line.endswith(" load 0.52 0.58 0.59"), line)

    def test_a_load_that_cannot_be_read_gives_load_unknown(self):
        # With no load file, the line says load unknown and nothing is raised.
        line = release.time_and_load(self.tmp / "no-loadavg")
        self.assertRegex(line, f"^{STAMP}$")
        self.assertTrue(line.endswith(" load unknown"), line)


class CopyTest(ReleaseCase):
    """The copy of the exit file of a row that another account runs."""

    def problem(self, path):
        return release.copy_problem(path, self.dev, LINE)

    def push_dev(self, files, clone=None):
        clone = clone or self.dev
        self.write_files(clone, files)
        self.commit(clone)
        self.git("-C", clone, "push", "-q", "origin", f"HEAD:{LINE}")

    def test_a_copy_of_the_head_that_holds_0_stands(self):
        self.assertIsNone(self.problem(self.write_copy("row", "0", self.dev_head())))

    def test_a_copy_followed_only_by_reports_stands(self):
        path = self.write_copy("row", "0", self.dev_head())
        self.push_dev({"impl/log/new4-report.md": report("new4", "patch")})
        self.assertIsNone(self.problem(path))

    def test_a_copy_that_holds_1_fails(self):
        self.assertIn("holds the exit code 1",
                      self.problem(self.write_copy("row", "1", self.dev_head())))

    def test_a_copy_followed_by_a_change_outside_impl_fails(self):
        path = self.write_copy("row", "0", self.dev_head())
        self.push_dev({"checks.tsv": "name\tcommand\taccount\tcap_seconds\n"})
        self.assertIn("changed outside impl/", self.problem(path))

    def test_a_copy_of_a_commit_not_on_the_line_fails(self):
        self.git("-C", self.dev, "checkout", "-q", "-b", "side")
        self.write_files(self.dev, {"impl/log/side-report.md": "side\n"})
        self.commit(self.dev)
        self.git("-C", self.dev, "push", "-q", "origin", "side")
        path = self.write_copy("row", "0", self.dev_head())
        self.assertIn(f"not on origin/{LINE}", self.problem(path))

    def test_a_copy_whose_second_line_is_not_a_commit_fails(self):
        self.assertIn("is not a commit",
                      self.problem(self.write_copy("row", "0", "not-a-commit")))

    def test_a_missing_copy_fails(self):
        self.assertIn("no copy", self.problem(self.srv / "checks" / PROJECT / "none.exit"))

    def test_a_copy_of_a_commit_only_on_the_dev_origin_stands_after_the_fetch(self):
        # Another account pushed the commit it ran the row on; this clone has not
        # fetched it yet, and prepare fetches before it judges the copy.
        other = self.tmp / "other-dev"
        self.git("clone", "-q", "-b", LINE, self.dev_origin, other)
        self.push_dev({"impl/log/other-report.md": "other\n"}, clone=other)
        commit = self.git("-C", other, "rev-parse", "HEAD").strip()
        self.assertNotEqual(run(["git", "-C", self.dev, "cat-file", "-e", commit],
                                env=self.genv).returncode, 0)
        self.assertIsNone(self.problem(self.write_copy("row", "0", commit)))


class VersionTest(ReleaseCase):
    def test_a_line_with_no_v_tag_gets_its_first_version(self):
        self.assertEqual(release.next_version(self.product, LINE), "0.7.0")

    def test_a_line_with_v_tags_gets_the_next_patch(self):
        # The line has releases 0.7.0 and 0.7.1; a tag of another line does not count.
        for tag in ("v0.7.0", "v0.7.1", "v0.6.9"):
            self.git("-C", self.product, "tag", tag)
        self.assertEqual(release.next_version(self.product, LINE), "0.7.2")

    def test_the_newest_tag_of_a_line_is_found_by_its_numbers(self):
        # Tags of the lines 0.9 and 0.10 are both in the history. The line 0.10 takes
        # only its own tags, and 0.9.10 is newer than 0.9.2 on the line 0.9.
        for tag in ("v0.9.2", "v0.10.0"):
            self.git("-C", self.product, "tag", tag)
        self.assertEqual(release.next_version(self.product, "0.10"), "0.10.1")
        self.assertEqual(release.next_version(self.product, "0.9"), "0.9.3")
        self.git("-C", self.product, "tag", "v0.9.10")
        self.assertEqual(release.next_version(self.product, "0.9"), "0.9.11")
        self.assertEqual(release.next_version(self.product, "0.1"), "0.1.0")


class ChangelogEntryTest(unittest.TestCase):
    def test_a_new_entry_replaces_the_entry_an_earlier_attempt_left(self):
        # A failed attempt at 0.7.0 already put its entry first; the next attempt's entry
        # takes its place, and the older entries stay as they were.
        old = CHANGELOG.replace("## 0.6.0", "## 0.7.0\n\nWhat changed: first try.\n\n## 0.6.0")
        merged = release.with_entry(old, "0.7.0", "## 0.7.0\n\nWhat changed: second try.\n")
        self.assertEqual(merged, CHANGELOG.replace(
            "## 0.6.0", "## 0.7.0\n\nWhat changed: second try.\n\n## 0.6.0"))

    def test_a_change_log_with_no_entry_gets_the_entry_after_its_title(self):
        merged = release.with_entry("# Change log\n", "0.1.0", "## 0.1.0\n\nText.\n")
        self.assertEqual(merged, "# Change log\n\n## 0.1.0\n\nText.\n")

    def test_an_entry_file_with_a_heading_of_its_own_is_refused(self):
        self.assertIn("heading", release.entry_problem("## 9.9.9\n" + ENTRY))
        self.assertIsNone(release.entry_problem(ENTRY))

    def test_the_part_that_names_who_asked_is_left_out_wherever_it_stands(self):
        # The part, which goes on for a second line, stands first, between two other
        # parts, or last: each time exactly its own lines are gone and the prose is that
        # of a file without the part.
        prose = ENTRY.strip()
        for place in ("What changed:", "Files and formats:", "Migration:"):
            with self.subTest(before=place):
                text = prose.replace(place, f"{REQUESTED_BY}\n{place}")
                self.assertEqual(release.without_left_out_part(text), (prose, True))
        self.assertEqual(release.without_left_out_part(f"{prose}\n\n{REQUESTED_BY}"),
                         (prose, True))
        self.assertEqual(release.without_left_out_part(prose), (prose, False))


SLUG = "someowner/somerepo"
TAG = f"v{LINE}.0"
STAGED = {"demo-0.7.0.tar.gz": b"the package\n", "demo-0.7.0-src.tar.gz": b"the source archive\n"}
SOURCE = "demo-0.7.0-src.tar.gz"
PACKAGE = "demo-0.7.0.tar.gz"
BADGE_PASSING = '<svg xmlns="http://www.w3.org/2000/svg"><text>CI</text><text>passing</text></svg>'
BADGE_FAILING = '<svg xmlns="http://www.w3.org/2000/svg"><text>CI</text><text>failing</text></svg>'

# Runs jig release with its upload limit made small, when a base and a block size are
# given, so that a test can watch an upload pass its limit in moments. Each connection
# that the tool opens appends its timeout to the log, in the order of the requests.
LAUNCHER = """\
import importlib.machinery
import importlib.util
import socket
import sys

tool, log, base, block = sys.argv[1:5]
loader = importlib.machinery.SourceFileLoader("jig_release", tool)
module = importlib.util.module_from_spec(importlib.util.spec_from_loader("jig_release", loader))
loader.exec_module(module)
if base:
    module.UPLOAD_BASE = int(base)
    module.UPLOAD_BLOCK = int(block)
connect = socket.create_connection


def logged(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, *args, **options):
    with open(log, "a", encoding="utf-8") as stream:
        stream.write(f"{timeout}\\n")
    return connect(address, timeout, *args, **options)


socket.create_connection = logged
sys.exit(module.main(sys.argv[5:]))
"""


class FakeGitHub(LoopbackServer):
    """The parts of GitHub that publish and verify use, for the repository someowner/somerepo.

    It serves releases by tag, makes releases and takes uploads with the token only, serves
    the download URLs of the files, the repository, which hides itself from a request with
    no login while it is private, and the badge of the workflow ci.yml. Every request is
    kept with the Authorization header it carried. As on GitHub, an upload with no
    User-Agent header is refused with 403; the User-Agent of each upload is kept in
    upload_agents.

    While private is set, a request with no login finds no release and no download URL,
    as on GitHub. The release asset API serves each file to the token, with the file
    itself or with a redirect to a storage address, as asset_answer says. The storage
    address refuses any request that carries a login, and the runs of ci.yml are served
    from runs, newest first, to the token. repo_answer turns the answer about the repository into an HTTP error, a
    body that is not JSON, one with no field private, or a redirect.

    Each file of a release has a state, as on GitHub. A file in a state other than
    uploaded cannot be downloaded: each attempt is answered with 404 and kept in
    unready_reads. The release asset API removes a file for the token, or answers the
    removal with the code that delete_answer gives; "gone" removes the file and still
    answers 404, as when it went away between the list and the removal. held_upload
    names a file whose upload is read with no byte taken ("stall") or a little at a
    time ("slow"), until the client gives up or release_held is set. window, when
    given, shrinks the receive buffer of each connection, so that a large upload cannot
    vanish into the buffers of the loopback network while it is held.
    """

    def __init__(self, window=None):
        self.window = window
        super().__init__(FakeGitHubHandler)
        self.releases = {}
        self.files = {}
        self.states = {}
        self.assets = {}
        self.next_asset = 1
        self.private = False
        self.asset_answer = "redirect"
        self.repo_answer = None
        self.runs = []
        self.badge = BADGE_PASSING
        self.uploads_left = None
        self.delete_answer = None
        self.held_upload = None
        self.release_held = threading.Event()
        self.unready_reads = []
        self.requests = []
        self.upload_agents = []

    def server_bind(self):
        if self.window:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self.window)
        super().server_bind()

    def make_release(self, tag):
        number = len(self.releases) + 1
        self.releases[tag] = {
            "id": number, "tag_name": tag, "assets": [],
            "upload_url": f"{self.url}/uploads/repos/{SLUG}/releases/{number}/assets{{?name,label}}"}
        return self.releases[tag]

    def add_file(self, tag, name, data, state="uploaded", size=None):
        """Add a file to a release and return its asset ID; size is that of data unless given."""
        path = f"/{SLUG}/releases/download/{tag}/{name}"
        self.files[path] = data
        self.states[path] = state
        number = self.next_asset
        self.next_asset += 1
        self.assets[number] = path
        self.releases[tag]["assets"].append({
            "name": name, "id": number, "state": state,
            "size": len(data) if size is None else size,
            "browser_download_url": self.url + path})
        return number

    def remove_file(self, number):
        path = self.assets.pop(number)
        del self.files[path], self.states[path]
        for release in self.releases.values():
            release["assets"] = [asset for asset in release["assets"] if asset["id"] != number]

    def readable(self, path):
        """Whether a file can be downloaded; an attempt on one that cannot is kept."""
        if self.states.get(path) == "uploaded":
            return True
        self.unready_reads.append(path)
        return False

    def posts(self):
        return [path for method, path, _ in self.requests if method == "POST"]

    def deletes(self, since=0):
        return [(path, login) for method, path, login in self.requests[since:]
                if method == "DELETE"]

    def asked(self, part, since=0):
        """Return the logins of the requests since that index whose path holds part."""
        return [login for _, path, login in self.requests[since:] if part in path]


class FakeGitHubHandler(QuietHandler):
    def answer(self, status, body, content_type="application/json"):
        """Answer with body, which is bytes or a value to send as JSON."""
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_body(status, data, content_type)

    def do_GET(self):
        hub = self.server
        login = self.headers.get("Authorization")
        hub.requests.append(("GET", self.path, login))
        parsed = urllib.parse.urlparse(self.path)
        release_prefix = f"/repos/{SLUG}/releases/tags/"
        asset_prefix = f"/repos/{SLUG}/releases/assets/"
        hidden = hub.private and login is None
        if parsed.path.startswith(release_prefix):
            release = hub.releases.get(parsed.path[len(release_prefix):])
            if release is None or hidden:
                self.send_error(404)
            else:
                self.answer(200, release)
        elif parsed.path.startswith(asset_prefix):
            self.asset(parsed.path[len(asset_prefix):], login)
        elif parsed.path.startswith("/storage/"):
            # Like the storage that GitHub redirects to: a second login is refused.
            path = hub.assets.get(int(parsed.path.split("/")[2]))
            if login is not None:
                self.send_error(400)
            elif not hub.readable(path):
                self.send_error(404)
            else:
                self.answer(200, hub.files[path], "application/octet-stream")
        elif parsed.path == f"/repos/{SLUG}":
            self.repo(hidden)
        elif parsed.path == f"/repos/{SLUG}/actions/workflows/ci.yml/runs":
            # As on GitHub, runs is newest first, and head_sha keeps only the runs of
            # that commit; with no head_sha every run is served, newest first.
            query = urllib.parse.parse_qs(parsed.query)
            runs = [run for run in hub.runs
                    if run.get("head_sha") in query.get("head_sha", [run.get("head_sha")])]
            if login != f"Bearer {TOKEN}" or query.get("branch") != ["master"] or \
                    query.get("per_page") != ["1"]:
                self.send_error(404)
            else:
                self.answer(200, {"total_count": len(runs), "workflow_runs": runs[:1]})
        elif parsed.path in hub.files and not hidden:
            if hub.readable(parsed.path):
                self.answer(200, hub.files[parsed.path], "application/octet-stream")
            else:
                self.send_error(404)
        elif parsed.path == f"/{SLUG}/actions/workflows/ci.yml/badge.svg" \
                and parsed.query == "branch=master":
            self.answer(200, hub.badge.encode(), "image/svg+xml")
        else:
            self.send_error(404)

    def asset(self, number, login):
        hub = self.server
        path = hub.assets.get(int(number)) if number.isdigit() else None
        if path is None or login != f"Bearer {TOKEN}":
            self.send_error(404)
        elif self.headers.get("Accept") != "application/octet-stream":
            # GitHub answers with the asset's description unless the file is asked for.
            self.answer(200, {"id": int(number), "name": path.rsplit("/", 1)[1]})
        elif not hub.readable(path):
            self.send_error(404)
        elif hub.asset_answer == "direct":
            self.answer(200, hub.files[path], "application/octet-stream")
        else:
            self.send_response(302)
            self.send_header("Location", f"{hub.url}/storage/{number}?signature=fixture")
            self.send_header("Content-Length", "0")
            self.end_headers()

    def repo(self, hidden):
        hub = self.server
        if hidden or hub.repo_answer == "error":
            self.send_error(404 if hidden else 500)
        elif hub.repo_answer == "text":
            self.answer(200, b"<html>not json</html>", "text/html")
        elif hub.repo_answer == "no field":
            self.answer(200, {"full_name": SLUG})
        elif hub.repo_answer == "moved":
            self.send_response(301)
            self.send_header("Location", f"{hub.url}/moved/{SLUG}")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.answer(200, {"full_name": SLUG, "private": hub.private})

    def do_POST(self):
        hub = self.server
        login = self.headers.get("Authorization")
        hub.requests.append(("POST", self.path, login))
        parsed = urllib.parse.urlparse(self.path)
        parts = parsed.path.split("/")
        if hub.held_upload and urllib.parse.parse_qs(parsed.query).get("name") == \
                [hub.held_upload[0]]:
            self.hold_upload(hub.held_upload[1])
            return
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if login != f"Bearer {TOKEN}":
            self.send_error(401)
            return
        if parsed.path == f"/repos/{SLUG}/releases":
            asked = json.loads(data)
            if asked["tag_name"] in hub.releases:
                self.send_error(422)
                return
            release = hub.make_release(asked["tag_name"])
            release.update(name=asked["name"], body=asked["body"])
            self.answer(201, release)
        elif parts[:5] == ["", "uploads", "repos", *SLUG.split("/")] and parts[-1] == "assets":
            agent = self.headers.get("User-Agent")
            hub.upload_agents.append(agent)
            if not agent:
                self.send_error(403)
                return
            if hub.uploads_left == 0:
                self.send_error(500)
                return
            if hub.uploads_left is not None:
                hub.uploads_left -= 1
            name = urllib.parse.parse_qs(parsed.query)["name"][0]
            release = next(release for release in hub.releases.values()
                           if release["id"] == int(parts[6]))
            if any(asset["name"] == name for asset in release["assets"]):
                self.send_error(422)
                return
            hub.add_file(release["tag_name"], name, data)
            self.answer(201, release["assets"][-1])
        else:
            self.send_error(404)

    def hold_upload(self, how):
        """Take an upload's body slowly or not at all, until the client gives up."""
        hub = self.server
        while not hub.release_held.is_set():
            if how == "stall":
                hub.release_held.wait(POLL)
                continue
            try:
                taken = self.rfile.read1(16384)
            except OSError:
                return
            if not taken:
                return
            time.sleep(0.02)

    def do_DELETE(self):
        hub = self.server
        login = self.headers.get("Authorization")
        hub.requests.append(("DELETE", self.path, login))
        prefix = f"/repos/{SLUG}/releases/assets/"
        number = self.path[len(prefix):] if self.path.startswith(prefix) else ""
        if login != f"Bearer {TOKEN}" or not number.isdigit() \
                or int(number) not in hub.assets:
            self.send_error(404)
        elif hub.delete_answer == "gone":
            hub.remove_file(int(number))
            self.send_error(404)
        elif hub.delete_answer:
            self.send_error(hub.delete_answer)
        else:
            hub.remove_file(int(number))
            self.send_response(204)
            self.end_headers()


class PublishCase(ReleaseCase):
    """The state after a prepare of 0.7.0, and a GitHub that has no release yet.

    The head of the product's line is the commit "Release 0.7.0", whose VERSION and top
    change log entry name 0.7.0; master of the product's origin is the commit before it,
    and master of the -dev origin is the commit before the line. The staging directory
    holds two files and their SHA256SUMS.
    """

    def setUp(self):
        super().setUp()
        self.git("-C", self.product, "push", "-q", "origin", "HEAD:refs/heads/master")
        changelog = CHANGELOG.replace("## 0.6.0", "## 0.7.0\n\nWhat changed: a new command.\n\n"
                                      "## 0.6.0")
        self.write_files(self.product, {"VERSION": "0.7.0\n", "CHANGELOG.md": changelog})
        self.commit(self.product, "Release 0.7.0\n\nCo-Authored-By: Someone <someone@example.com>")
        self.git("-C", self.product, "push", "-q", "origin", LINE)
        self.release_commit = self.origin_head()
        self.dev_line = self.git("--git-dir", self.dev_origin, "rev-parse", LINE).strip()
        self.staging.mkdir(parents=True)
        sums = ""
        for name, data in sorted(STAGED.items()):
            (self.staging / name).write_bytes(data)
            sums += f"{hashlib.sha256(data).hexdigest()}  {name}\n"
        (self.staging / "SHA256SUMS").write_text(sums, encoding="utf-8")
        self.start_hub()

    def start_hub(self, window=None):
        self.hub = serve(self, FakeGitHub(window))
        self.addCleanup(self.hub.release_held.set)

    def stage(self, name, data):
        """Put other bytes into a staged file, with SHA256SUMS to match."""
        (self.staging / name).write_bytes(data)
        sums = "".join(f"{release.file_hash(self.staging / staged)}  {staged}\n"
                       for staged in sorted(STAGED))
        (self.staging / "SHA256SUMS").write_text(sums, encoding="utf-8")

    def release(self, *args, launcher=None):
        """Run jig release in the -dev clone with the fake GitHub; return code, out, err.

        launcher, when given, is the list of the launcher script and its arguments, which
        run the tool in place of its own entry point.
        """
        command = [sys.executable, *launcher] if launcher else [RELEASE]
        result = run([*command, PROJECT, *args], cwd=self.dev,
                     env=self.env(JIG_GITHUB_API=self.hub.url, JIG_GITHUB_WEB=self.hub.url))
        return result.returncode, result.stdout, result.stderr

    def launcher(self, base="", block=""):
        """Return the launcher's arguments, with the limit made small if base is given,
        and the path of its log of connection timeouts."""
        script = self.tmp / "launch.py"
        script.write_text(LAUNCHER, encoding="utf-8")
        log = self.tmp / "connections.txt"
        return [script, RELEASE, log, base, block], log

    def refs(self, bare):
        return self.git("--git-dir", bare, "for-each-ref", "--format=%(objectname) %(refname)")

    def all_refs(self):
        return (self.refs(self.origin), self.refs(self.dev_origin),
                self.git("-C", self.product, "tag", "--list"),
                self.git("-C", self.dev, "tag", "--list"))

    def tag_target(self, bare):
        return self.git("--git-dir", bare, "rev-parse", f"{TAG}^{{commit}}").strip()

    def master(self, bare):
        return self.git("--git-dir", bare, "rev-parse", "master").strip()

    def staged_bytes(self):
        return {name: (self.staging / name).read_bytes() for name in
                ("SHA256SUMS", *STAGED)}

    def hub_files(self, tag=TAG):
        return {asset["name"]: self.hub.files[urllib.parse.urlparse(
            asset["browser_download_url"]).path] for asset in self.hub.releases[tag]["assets"]}

    def assert_publish_failed_at(self, result, step, reason):
        """publish exits 1 with one line naming the step and the reason."""
        code, _, err = result
        self.assertEqual(code, 1, result)
        lines = err.splitlines()
        self.assertEqual(len(lines), 1, result)
        self.assertIn(f"publish failed at {step}: ", lines[0])
        self.assertIn(reason, lines[0])

    def assert_verify_failed_at(self, step, reason):
        """verify of 0.7.0 exits 1 with one line naming the step and the reason."""
        code, _, err = result = self.release("verify", "0.7.0")
        self.assertEqual(code, 1, result)
        self.assertEqual(len(err.splitlines()), 1, result)
        self.assertIn(f"verify failed at {step}: ", err)
        self.assertIn(reason, err)

    def assert_untouched(self, before):
        """Neither origin, neither clone's tags and GitHub saw any change."""
        self.assertEqual(self.all_refs(), before)
        self.assertEqual(self.hub.posts(), [])


class PublishPassTest(PublishCase):
    def test_publish_tags_releases_reads_back_and_merges_both_repos(self):
        # A staged 0.7.0 on a line that master trails in both repos: publish exits 0,
        # each origin has the annotated tag at its line's head and master at that head,
        # the release holds the staged files and their sums, the readback carried no
        # login, and neither clone's git config changed. The repo is public, and publish
        # says so before its first action.
        configs = [self.git("-C", clone, "config", "--local", "--list")
                   for clone in (self.product, self.dev)]
        result = self.release("publish")
        self.assertEqual(result[0], 0, result)
        out = result[1]
        self.assertLess(out.index(f"the repo {SLUG} is public\n"),
                        out.index("publish 6/11: the tag in the product\n"))
        self.assertIn("files of the release match the staged files, read with no login\n"
                      "jig release: publish 10/11", out)
        self.assertEqual(self.tag_target(self.origin), self.release_commit)
        self.assertEqual(self.tag_target(self.dev_origin), self.dev_line)
        for bare in (self.origin, self.dev_origin):
            self.assertEqual(self.git("--git-dir", bare, "cat-file", "-t", TAG).strip(), "tag")
        self.assertEqual(self.master(self.origin), self.release_commit)
        self.assertEqual(self.master(self.dev_origin), self.dev_line)
        self.assertEqual(self.hub_files(), self.staged_bytes())
        # With no record of a CI result, the notes are the change log entry alone.
        self.assertEqual(self.hub.releases[TAG]["body"], "What changed: a new command.\n")
        readback = [login for method, path, login in self.hub.requests
                    if method == "GET" and (path.endswith(f"/tags/{TAG}") or "/download/" in path)]
        self.assertIn(None, readback)
        downloads = [login for _, path, login in self.hub.requests if "/download/" in path]
        self.assertEqual(set(downloads), {None})
        last_upload = max(number for number, (method, _, _) in enumerate(self.hub.requests)
                          if method == "POST")
        self.assertEqual(set(self.hub.asked("/", last_upload + 1)), {None})
        self.assertEqual(self.hub.asked("/releases/assets/"), [])
        self.assertEqual([self.git("-C", clone, "config", "--local", "--list")
                          for clone in (self.product, self.dev)], configs)
        for number, name in enumerate(("the staged release", "SHA256SUMS of the staged files",
                                       "the release commit",
                                       "the merge to master can fast-forward",
                                       "the visibility"), 1):
            self.assertIn(f"publish {number}/11: {name}\n", out)
        self.assertIn("publish 9/11: the readback\n", out)

    def test_a_first_publish_keeps_its_lines_and_gives_each_upload_the_limit_of_its_file(self):
        # GitHub has no release yet, and the package is staged with 131073 bytes, one
        # more than 128 KiB. publish prints exactly the steps and lines that it printed
        # before a rerun could keep or remove a release file, with no line about a kept
        # release or a kept file, and nothing on stderr. It opens one connection for each
        # request: each upload gets the limit of its own file, 61 s for SHA256SUMS and
        # the source archive and 62 s for the package, and every other request, the
        # reads of the API and of the files and the request that makes the release, gets
        # 60 s. Each of the three uploads names the tool in its User-Agent header.
        self.stage("demo-0.7.0.tar.gz", b"p" * 131073)
        launcher, log = self.launcher()
        result = self.release("publish", launcher=launcher)
        self.assertEqual(result[0], 0, result)
        self.assertEqual(result[2], "")
        timeouts = [float(text) for text in log.read_text(encoding="utf-8").split()]
        expected = []
        for method, path, _ in self.hub.requests:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
            if method == "POST" and "/uploads/" in path:
                size = (self.staging / query["name"][0]).stat().st_size
                expected.append(float(release.upload_limit(size)))
            else:
                expected.append(60.0)
        self.assertEqual(timeouts, expected)
        self.assertEqual(sorted(timeout for timeout in timeouts if timeout != 60), [61, 61, 62])
        self.assertEqual(self.hub.upload_agents, ["jig-release"] * 3)
        steps = ("the staged release", "SHA256SUMS of the staged files", "the release commit",
                 "the merge to master can fast-forward", "the visibility",
                 "the tag in the product", "the tag in -dev", "the GitHub release",
                 "the readback", "the merge to master in the product",
                 "the merge to master in -dev")
        said = {
            1: [f"version 0.7.0, files in {self.staging}"],
            3: [f"release commit {self.release_commit}, -dev commit {self.dev_line}"],
            5: [f"the repo {SLUG} is public"],
            6: [f"{TAG} pushed to the origin of the product"],
            7: [f"{TAG} pushed to the origin of -dev"],
            8: [f"made the release {TAG} of {SLUG}", "uploaded SHA256SUMS",
                "uploaded demo-0.7.0-src.tar.gz", "uploaded demo-0.7.0.tar.gz"],
            9: ["the 3 files of the release match the staged files, read with no login"],
            10: [f"master of the product has the tree of {self.release_commit}"],
            11: [f"master of -dev has the tree of {self.dev_line}"],
        }
        expected = []
        for number, name in enumerate(steps, 1):
            expected.append(f"jig release: publish {number}/11: {name}")
            expected += [f"jig release:   {text}" for text in said.get(number, [])]
        expected.append(f"jig release: {PROJECT} 0.7.0 is published: {TAG} at "
                        f"{self.release_commit}")
        self.assertEqual(result[1].splitlines(), expected)

    def test_a_private_repo_publishes_and_verifies_with_the_token(self):
        # The repo is private, so its download URLs and its badge answer no request with
        # no login, and the release asset API redirects to a storage address that
        # refuses the token. publish says the repo is private before its first action,
        # reads each file back through the asset API with the token, follows each
        # redirect with no login, and touches no download URL. A second publish finds
        # every file on the release with the staged hash, read the same way, and
        # uploads nothing. verify then passes when the run of ci.yml on master at the
        # release commit succeeded, and does not fail at the visibility; a run that
        # failed fails it with its ID, commit and conclusion in the line.
        self.hub.private = True
        self.hub.runs = [{"id": 41, "head_sha": self.release_commit, "status": "completed",
                          "conclusion": "success"}]
        result = self.release("publish")
        self.assertEqual(result[0], 0, result)
        out = result[1]
        self.assertLess(out.index(f"the repo {SLUG} is private\n"),
                        out.index("publish 6/11: the tag in the product\n"))
        self.assertIn("the 3 files of the release match the staged files, read with the "
                      "token\n", out)
        self.assertEqual(self.hub_files(), self.staged_bytes())
        self.assertEqual(self.master(self.origin), self.release_commit)
        self.assertEqual(self.hub.asked("/download/"), [])
        self.assertEqual(set(self.hub.asked("/releases/assets/")), {f"Bearer {TOKEN}"})
        self.assertEqual(set(self.hub.asked("/storage/")), {None})
        self.assertEqual(len(self.hub.asked("/storage/")), 3)
        seen = len(self.hub.requests)
        posts = len(self.hub.posts())
        again = self.release("publish")
        self.assertEqual(again[0], 0, again)
        self.assertEqual(len(self.hub.posts()), posts)
        self.assertEqual(again[1].count("is on the release already, with the staged size and "
                                        "hash\n"), 3)
        self.assertEqual(len(self.hub.asked("/releases/assets/", seen)), 6)
        self.assertEqual(self.hub.asked("/download/", seen), [])
        verified = self.release("verify", "0.7.0")
        self.assertEqual(verified[0], 0, verified)
        self.assertIn(f"the repo {SLUG} is private\n", verified[1])
        self.assertIn("read with the token\n", verified[1])
        self.assertEqual(self.hub.asked("/download/"), [])
        self.assertEqual(self.hub.asked("/badge.svg"), [])
        self.hub.runs[0]["conclusion"] = "failure"
        self.assert_verify_failed_at(
            "the CI state of master",
            f"run 41 of ci.yml on master, at the commit {self.release_commit}, has the "
            f"conclusion failure")

    def test_dry_run_changes_nothing_and_prints_each_action(self):
        # The same state with --dry-run: exit 0, the visibility is read and printed, every
        # action says what it would do, and no ref on either origin or clone moved and
        # GitHub got no write.
        before = self.all_refs()
        result = self.release("publish", "--dry-run")
        self.assertEqual(result[0], 0, result)
        self.assert_untouched(before)
        self.assertIn(f"the repo {SLUG} is public\n", result[1])
        self.assertIn("would read the release v0.7.0 and its files back with no login",
                      result[1])
        self.assertEqual(result[1].count("would make and push the annotated tag"), 2)
        for text in (f"would make the release {TAG}", "would upload SHA256SUMS",
                     "would read the release", "would push"):
            self.assertIn(text, result[1])
        self.assertEqual(result[1].count("would push "), 2)

    def test_the_record_of_ci_not_green_adds_one_plain_line_to_the_notes(self):
        # prepare --no-ci-block left its record of 0.7.0: --dry-run says that it would
        # add the result, and publish makes the release with the entry, an empty line and
        # one sentence as its notes, without a line of the record.
        record = self.staging.parent / f"{LINE}.0-ci.txt"
        lines = ("jig release: CI run 11 of abc: completed, conclusion failure\n"
                 "jig release: CI not green on the release commit; the release goes on "
                 "(--no-ci-block)\n")
        record.write_text(lines, encoding="utf-8")
        dry = self.release("publish", "--dry-run")
        self.assertEqual(dry[0], 0, dry)
        self.assertIn(f"would add the CI result of {LINE}.0-ci.txt to the notes\n", dry[1])
        result = self.release("publish")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.hub.releases[TAG]["body"],
                         "What changed: a new command.\n\nCI did not pass on this commit.\n")

    def test_publish_and_verify_run_while_a_prepare_holds_the_build_lock(self):
        # A prepare of the project holds the lock of its build folder: a dry run of
        # publish passes and verify gets past the lock to its own checks, because neither
        # takes the lock.
        lock = self.home / ".cache" / "jig" / PROJECT / "tmp" / f"jig-build-{PROJECT}.lock"
        lock.parent.mkdir(parents=True)
        holder = subprocess.Popen([sys.executable, "-c", HOLD_LOCK, str(lock)],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline(), "locked\n")
        result = self.release("publish", "--dry-run")
        self.assertEqual(result[0], 0, result)
        result = self.release("verify", f"{LINE}.0")
        self.assertNotIn("another prepare", result[2])

    def test_a_rerun_after_a_stop_between_the_tag_and_the_upload_acts_only_on_what_is_missing(self):
        # The first run tags both repos, makes the release and uploads one file, then an
        # upload fails. The rerun keeps both tags as they are, makes no second release,
        # uploads the two missing files only, and merges.
        self.hub.uploads_left = 1
        first = self.release("publish")
        self.assert_publish_failed_at(first, "the GitHub release", "HTTP 500")
        self.assertEqual(len(self.hub.releases[TAG]["assets"]), 1)
        self.assertNotEqual(self.master(self.origin), self.release_commit)
        tags = [self.git("--git-dir", bare, "rev-parse", TAG) for bare in
                (self.origin, self.dev_origin)]
        self.hub.uploads_left = None
        seen = len(self.hub.requests)
        second = self.release("publish")
        self.assertEqual(second[0], 0, second)
        self.assertEqual([self.git("--git-dir", bare, "rev-parse", TAG) for bare in
                          (self.origin, self.dev_origin)], tags)
        self.assertEqual(second[1].count(f"{TAG} exists already on the origin"), 2)
        posts = [path for method, path, _ in self.hub.requests[seen:] if method == "POST"]
        self.assertEqual(len(posts), 2, posts)
        self.assertTrue(all("/uploads/" in path for path in posts), posts)
        self.assertEqual(self.hub_files(), self.staged_bytes())
        self.assertEqual(self.master(self.origin), self.release_commit)

    def test_a_rerun_after_a_complete_publish_changes_nothing(self):
        # A second publish of the same release finds every result in place: exit 0, no
        # write to GitHub, and no ref moved.
        self.assertEqual(self.release("publish")[0], 0)
        before = self.all_refs()
        posts = len(self.hub.posts())
        result = self.release("publish")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.all_refs(), before)
        self.assertEqual(len(self.hub.posts()), posts)
        self.assertIn(f"master of the product is at {self.release_commit} already", result[1])

    def test_a_dev_tag_at_an_earlier_head_of_the_line_still_matches(self):
        # A run that stopped after the tags; then a report commit lands on the -dev line.
        # The rerun keeps the -dev tag at the older head and moves master to the new one.
        self.hub.uploads_left = 0
        self.assert_publish_failed_at(self.release("publish"), "the GitHub release", "HTTP 500")
        self.git("-C", self.dev, "checkout", "-q", LINE)
        self.write_files(self.dev, {"impl/log/new4-report.md": report("new4", "patch")})
        self.commit(self.dev, "log: new4")
        self.git("-C", self.dev, "push", "-q", "origin", LINE)
        self.hub.uploads_left = None
        result = self.release("publish")
        self.assertEqual(result[0], 0, result)
        self.assertEqual(self.tag_target(self.dev_origin), self.dev_line)
        self.assertEqual(self.master(self.dev_origin), self.dev_head())


class PreparedNotesTest(PublishCase):
    """prepare and then publish of 0.7.0, so that the notes come from a real prepare."""

    def setUp(self):
        # Only the fixture of prepare: prepare itself makes the release commit and the
        # staged files that PublishCase would put there.
        ReleaseCase.setUp(self)
        self.git("-C", self.product, "push", "-q", "origin", "HEAD:refs/heads/master")
        self.start_hub()

    def published_notes(self):
        result = self.release("publish")
        self.assertEqual(result[0], 0, result)
        return self.hub.releases[TAG]["body"]

    def test_the_change_log_and_the_notes_do_not_name_who_asked_for_the_release(self):
        # The entry file ends with a part Requested by: of two lines. prepare says that
        # it leaves the part out, the change log is the one that a file without the part
        # gives, the notes are the three other parts, and the entry file is unchanged.
        text = f"{ENTRY}\n{REQUESTED_BY}"
        self.entry.write_text(text, encoding="utf-8")
        result = self.prepare()
        self.assertEqual(result[0], 0, result)
        self.assertEqual(result[1].count(LEFT_OUT), 1, result[1])
        self.assertEqual(self.entry.read_text(encoding="utf-8"), text)
        changelog = self.git("--git-dir", self.origin, "show", f"{LINE}:CHANGELOG.md")
        self.assertEqual(changelog, RELEASED_CHANGELOG)
        notes = self.published_notes()
        self.assertEqual(notes, ENTRY)
        for line in (changelog + notes).splitlines():
            self.assertFalse(line.startswith(("Units:", "Requested by:")), line)

    def test_the_notes_of_a_release_with_red_ci_say_only_that_ci_did_not_pass(self):
        # The run of the release commit has a failed job, and prepare --no-ci-block goes
        # on and records the run. The notes are the entry, an empty line and one
        # sentence: they hold neither the ID of the run nor the hash of the commit, and
        # what publish adds names neither the tool nor the option.
        run_id = 90210317
        self.api.runs = [{"id": run_id, "status": "completed", "conclusion": "failure"}]
        self.api.jobs = {run_id: [FAILED_JOB]}
        result = self.prepare(options=("--no-ci-block",))
        self.assertEqual(result[0], 0, result)
        record = (self.staging.parent / f"{LINE}.0-ci.txt").read_text(encoding="utf-8")
        self.assertIn(f"CI run {run_id} of {self.origin_head()}", record)
        notes = self.published_notes()
        self.assertTrue(notes.startswith(ENTRY), notes)
        self.assertTrue(notes.endswith("\n\nCI did not pass on this commit.\n"), notes)
        self.assertNotIn(str(run_id), notes)
        self.assertNotIn(self.origin_head(), notes)
        added = notes[len(ENTRY):]
        self.assertEqual(added, "\nCI did not pass on this commit.\n")
        self.assertNotIn("jig", added)
        self.assertNotIn("--no-ci-block", added)


class PublishFailTest(PublishCase):
    def test_no_staged_release_stops_publish_at_the_first_check(self):
        # No staging directory for 0.7.0: publish fails at its first check and changes
        # nothing.
        shutil.rmtree(self.staging)
        before = self.all_refs()
        self.assert_publish_failed_at(self.release("publish", "--dry-run"),
                                      "the staged release", "no staged release of 0.7.0")
        self.assert_publish_failed_at(self.release("publish"), "the staged release",
                                      "no staged release of 0.7.0")
        self.assert_untouched(before)

    def test_a_staged_file_that_differs_from_its_sum_stops_publish(self):
        # The package changed after SHA256SUMS was written: publish fails at the sums.
        (self.staging / "demo-0.7.0.tar.gz").write_bytes(b"another package\n")
        before = self.all_refs()
        self.assert_publish_failed_at(self.release("publish"), "SHA256SUMS of the staged files",
                                      "demo-0.7.0.tar.gz does not match its hash")
        self.assert_untouched(before)

    def test_a_staged_file_that_sha256sums_does_not_list_stops_publish(self):
        # A third file in the staging directory that the sums do not name: publish fails.
        (self.staging / "stray.txt").write_text("stray\n", encoding="utf-8")
        self.assert_publish_failed_at(self.release("publish"), "SHA256SUMS of the staged files",
                                      "not listed ['stray.txt']")

    def push_release_commit(self, files):
        """Push another "Release 0.7.0" commit with these files to the product's line."""
        self.write_files(self.product, files)
        self.commit(self.product, "Release 0.7.0")
        self.git("-C", self.product, "push", "-q", "origin", LINE)

    def test_a_line_head_whose_version_file_names_another_version_stops_publish(self):
        # The head of the line is a release commit whose VERSION reads 0.7.9: publish
        # fails at the release commit.
        self.push_release_commit({"VERSION": "0.7.9\n"})
        before = self.all_refs()
        self.assert_publish_failed_at(self.release("publish"), "the release commit",
                                      "VERSION at")
        self.assert_untouched(before)

    def test_a_line_head_whose_top_change_log_entry_is_another_version_stops_publish(self):
        # The head's change log starts with the entry of 0.6.0: publish fails.
        self.push_release_commit({"CHANGELOG.md": CHANGELOG})
        self.assert_publish_failed_at(self.release("publish"), "the release commit",
                                      "the top entry of CHANGELOG.md")

    def test_a_commit_after_the_release_commit_stops_publish(self):
        # A unit pushed another commit after the release commit: the head is not the
        # commit that prepare proved, so publish fails at the release commit.
        self.change_product({"later.txt": "later\n"})
        self.assert_publish_failed_at(self.release("publish"), "the release commit",
                                      "not 'Release 0.7.0'")

    def test_a_product_clone_without_a_push_url_stops_publish(self):
        # The product clone has no push URL of its own, so a tag push would go to the
        # fetch URL: publish fails at the release commit.
        self.git("-C", self.product, "config", "--unset", "remote.origin.pushurl")
        before = self.all_refs()
        self.assert_publish_failed_at(self.release("publish"), "the release commit",
                                      "remote.origin.pushurl")
        self.assert_untouched(before)

    def diverge_master(self, clone):
        """Push to master a commit off the line, so that master is no longer behind it."""
        side = self.git("-C", clone, "commit-tree", "-p", "refs/remotes/origin/master",
                        "-m", "side", "refs/remotes/origin/master^{tree}").strip()
        self.git("-C", clone, "push", "-q", "origin", f"{side}:refs/heads/master")

    def test_a_product_master_off_the_line_stops_publish_before_any_action(self):
        # Master of the product holds a commit the line does not: publish fails at the
        # merge check before it tags or releases anything.
        self.diverge_master(self.product)
        before = self.all_refs()
        self.assert_publish_failed_at(self.release("publish"),
                                      "the merge to master can fast-forward",
                                      "master of the product")
        self.assert_untouched(before)

    def test_a_dev_master_off_the_line_stops_publish_before_any_action(self):
        # The same for master of -dev.
        self.git("-C", self.dev, "fetch", "-q", "origin")
        self.diverge_master(self.dev)
        before = self.all_refs()
        self.assert_publish_failed_at(self.release("publish"),
                                      "the merge to master can fast-forward", "master of -dev")
        self.assert_untouched(before)

    def test_a_visibility_that_cannot_be_read_stops_publish_before_the_tag(self):
        # The repo is private, and its visibility cannot be read: the API answers with
        # an HTTP error, with a body that is not JSON, or with no field private. Each
        # time publish exits 1 at the visibility with one line that names the repo and
        # the reason, and neither origin got a tag, GitHub got no write and nothing was
        # pushed.
        self.hub.private = True
        before = self.all_refs()
        for answer, reason in (("error", "HTTP 500"), ("text", "did not answer with JSON"),
                               ("no field", "is not true or false")):
            with self.subTest(answer=answer):
                self.hub.repo_answer = answer
                result = self.release("publish")
                self.assert_publish_failed_at(result, "the visibility", reason)
                self.assertIn(f"the visibility of the repo {SLUG}: ", result[2])
                self.assert_untouched(before)

    def test_a_tag_that_exists_at_another_commit_is_refused(self):
        # v0.7.0 is on the product's origin already, at a commit off the line: publish
        # refuses it before the step of the GitHub release, and tags nothing in -dev,
        # makes no release and merges nothing.
        side = self.git("-C", self.product, "commit-tree", "-p", self.release_commit,
                        "-m", "side", f"{self.release_commit}^{{tree}}").strip()
        self.git("-C", self.product, "tag", "-a", TAG, "-m", "elsewhere", side)
        self.git("-C", self.product, "push", "-q", "origin", f"refs/tags/{TAG}")
        self.git("-C", self.product, "tag", "-d", TAG)
        result = self.release("publish")
        self.assert_publish_failed_at(result, "the tag in the product", f"points at {side}")
        self.assertNotIn("the GitHub release", result[1])
        self.assertEqual(self.git("--git-dir", self.dev_origin, "tag", "--list"), "")
        self.assertEqual(self.hub.posts(), [])
        self.assertNotEqual(self.master(self.origin), self.release_commit)

    def test_a_release_file_with_another_hash_is_refused(self):
        # GitHub holds the release already, with a package of other bytes: publish fails
        # at the release, uploads nothing and merges nothing.
        self.hub.make_release(TAG)
        self.hub.add_file(TAG, "demo-0.7.0.tar.gz", b"other bytes\n")
        result = self.release("publish")
        self.assert_publish_failed_at(result, "the GitHub release",
                                      "demo-0.7.0.tar.gz with another hash")
        self.assertEqual(self.hub.posts(), [])
        self.assertNotEqual(self.master(self.origin), self.release_commit)

    def test_a_file_read_back_with_no_login_that_differs_stops_publish(self):
        # Every upload lands, but the download URL serves other bytes: the readback
        # fails and master is not moved.
        original = FakeGitHub.add_file

        def add_changed(hub, tag, name, data):
            original(hub, tag, name, data + b"changed")

        self.hub.add_file = add_changed.__get__(self.hub)
        result = self.release("publish")
        self.assert_publish_failed_at(result, "the readback",
                                      "read with no login, differs from the staged file")
        self.assertNotEqual(self.master(self.origin), self.release_commit)

    def test_a_master_whose_tree_differs_after_the_push_fails_the_merge_check(self):
        # The product's origin moves master back after each push, as a broken server
        # might: the merge check after the fetch sees another tree and fails.
        hook = self.origin / "hooks" / "post-receive"
        hook.write_text("#!/bin/sh\ngit update-ref refs/heads/master "
                        f"{self.release_commit}^\n", encoding="utf-8")
        hook.chmod(0o755)
        result = self.release("publish")
        self.assert_publish_failed_at(result, "the merge to master in the product",
                                      "the merge check")
        self.assertNotEqual(self.master(self.dev_origin), self.dev_line)


class UploadLimitTest(PublishCase):
    def test_an_upload_that_stalls_or_only_crawls_fails_at_the_limit_of_its_file(self):
        # The package is 16 MiB, more than the buffers of the loopback network take in,
        # and the limit is made 1 s for each file. First the server takes no byte of the
        # package's body; then, in a rerun, it reads the body all the time at about
        # 800 KiB/s, below the 16 MiB in 1 s that the limit asks for, so that no single
        # wait comes near the limit. Each time publish exits 1 with the line of a failed
        # upload that names the package, its size and the limit, and ends soon after the
        # limit, because the limit holds for the send of the whole body.
        self.start_hub(window=8192)
        size = 16 << 20
        self.stage(PACKAGE, b"p" * size)
        launcher, _ = self.launcher(base="0", block=str(size))
        for how in ("stall", "slow"):
            with self.subTest(how=how):
                self.hub.held_upload = (PACKAGE, how)
                started = time.monotonic()
                result = self.release("publish", launcher=launcher)
                # A run that the limit of 1 s ends takes a second or two, and a busy
                # host adds BUSY_DELAY at a few of its steps; a limit that held only
                # for each read would let the slow send run on for 20 s.
                self.assertLess(time.monotonic() - started, 2 * SHORT_CAP)
                self.assert_publish_failed_at(
                    result, "the GitHub release",
                    f"the upload of {PACKAGE} ({size} bytes, limit 1 s) failed: the send "
                    f"of the file took longer than the limit")
                self.assertEqual(len(self.hub.releases[TAG]["assets"]), 2)


class UploadLimitValueTest(unittest.TestCase):
    def test_the_limit_is_60_s_plus_1_s_for_each_started_128_kib(self):
        # The sizes at each edge of a block of 128 KiB, and the source archive of 129404073
        # bytes that once failed at a limit of 60 s.
        for size, limit in ((0, 60), (1, 61), (131072, 61), (131073, 62), (129404073, 1048)):
            with self.subTest(size=size):
                self.assertEqual(release.upload_limit(size), limit)


class RerunTest(PublishCase):
    """A rerun of publish on a release that an earlier run left behind."""

    def failed_upload(self, private):
        """Leave the state of an upload that failed partway, as GitHub shows it.

        A first run tags both repos, makes the release and uploads SHA256SUMS; then the
        upload server answers the upload of the source archive with HTTP 500, which fails
        the run with one line that names the file, its size and its limit of 61 s. GitHub
        then lists that file in the state starter, with some of its bytes. Returns the
        asset ID of that file.
        """
        self.hub.private = private
        self.hub.uploads_left = 1
        result = self.release("publish")
        self.assert_publish_failed_at(
            result, "the GitHub release",
            f"the upload of {SOURCE} ({len(STAGED[SOURCE])} bytes, limit 61 s) failed: POST ")
        self.assertTrue(result[2].rstrip().endswith(": HTTP 500"), result)
        self.hub.uploads_left = None
        return self.hub.add_file(TAG, SOURCE, STAGED[SOURCE][:4], state="starter",
                                 size=len(STAGED[SOURCE]))

    def assert_rerun_removes_the_starter_file_and_uploads_it_again(self, private):
        # A dry run first prints that it would remove the starter file and upload it,
        # and sends no DELETE and no POST. The rerun then keeps both tags, the release and
        # SHA256SUMS, each with its line, removes the starter file with one DELETE with
        # the token and its line, uploads it and the package once each, never asks for
        # the bytes of the starter file, and exits 0 after the readback, with the release
        # equal to the staged files.
        starter = self.failed_upload(private)
        seen = len(self.hub.requests)
        dry = self.release("publish", "--dry-run")
        self.assertEqual(dry[0], 0, dry)
        self.assertIn(f"would remove {SOURCE}\njig release:   would upload {SOURCE}\n", dry[1])
        self.assertEqual([method for method, _, _ in self.hub.requests[seen:]
                          if method not in ("GET", "HEAD")], [])
        seen = len(self.hub.requests)
        result = self.release("publish")
        self.assertEqual(result[0], 0, result)
        out = result[1]
        lines = [f"{TAG} exists already on the origin of the product, at {self.release_commit}",
                 f"{TAG} exists already on the origin of -dev, at {self.dev_line}",
                 f"the release {TAG} exists already",
                 "SHA256SUMS is on the release already, with the staged size and hash",
                 f"removed {SOURCE}, an upload that did not complete (state starter)",
                 f"uploaded {SOURCE}", f"uploaded {PACKAGE}"]
        places = [out.index(f"jig release:   {line}\n") for line in lines]
        self.assertEqual(places, sorted(places))
        self.assertEqual(self.hub.deletes(seen),
                         [(f"/repos/{SLUG}/releases/assets/{starter}", f"Bearer {TOKEN}")])
        uploads = [urllib.parse.parse_qs(urllib.parse.urlparse(path).query)["name"][0]
                   for method, path, _ in self.hub.requests[seen:] if method == "POST"]
        self.assertEqual(uploads, [SOURCE, PACKAGE])
        self.assertEqual(self.hub.unready_reads, [])
        self.assertEqual(self.hub_files(), self.staged_bytes())
        self.assertEqual(self.master(self.origin), self.release_commit)

    def test_a_rerun_on_a_public_repo_replaces_the_file_that_did_not_upload(self):
        self.assert_rerun_removes_the_starter_file_and_uploads_it_again(private=False)

    def test_a_rerun_on_a_private_repo_replaces_the_file_that_did_not_upload(self):
        self.assert_rerun_removes_the_starter_file_and_uploads_it_again(private=True)

    def test_a_kept_file_that_differs_or_a_file_in_another_state_stops_before_any_removal(self):
        # The release holds the package in the state uploaded and the source archive in
        # the state starter. The package has another size, then the staged size and other
        # bytes, then the state open. Each time publish exits 1 at the GitHub release with
        # one line, sends no DELETE and uploads nothing, the package stays on the release,
        # and the bytes of a file in the state open are never asked for.
        self.hub.make_release(TAG)
        package = self.hub.add_file(TAG, PACKAGE, b"x" * (len(STAGED[PACKAGE]) + 1))
        self.hub.add_file(TAG, SOURCE, b"", state="starter", size=len(STAGED[SOURCE]))
        listed = self.hub.releases[TAG]["assets"][0]
        path = self.hub.assets[package]
        for case, data, state, reason in (
                ("size", b"x" * (len(STAGED[PACKAGE]) + 1), "uploaded",
                 f"holds {PACKAGE} with another size than the staged file"),
                ("hash", b"x" * len(STAGED[PACKAGE]), "uploaded",
                 f"holds {PACKAGE} with another hash than the staged file"),
                ("state", STAGED[PACKAGE], "open",
                 f"the release {TAG} holds {PACKAGE} in the state open, not uploaded and "
                 f"not starter")):
            with self.subTest(case=case):
                self.hub.files[path] = data
                self.hub.states[path] = listed["state"] = state
                listed["size"] = len(data)
                result = self.release("publish")
                self.assert_publish_failed_at(result, "the GitHub release", reason)
                self.assertEqual(self.hub.deletes(), [])
                self.assertEqual(self.hub.posts(), [])
                self.assertEqual(self.hub_files()[PACKAGE], data)
        self.assertEqual(self.hub.unready_reads, [])

    def test_a_removal_that_fails_stops_the_step_and_one_that_finds_no_file_goes_on(self):
        # The API answers the removal of the starter file with HTTP 500: publish exits 1
        # with one line that names the file, and uploads nothing. Then it answers 404
        # after the file went away: the rerun says the file was gone already, uploads it
        # and exits 0.
        self.failed_upload(private=False)
        posts = len(self.hub.posts())
        self.hub.delete_answer = 500
        self.assert_publish_failed_at(
            self.release("publish"), "the GitHub release",
            f"the removal of {SOURCE}, an upload that did not complete, failed: DELETE ")
        self.assertEqual(len(self.hub.posts()), posts)
        self.hub.delete_answer = "gone"
        result = self.release("publish")
        self.assertEqual(result[0], 0, result)
        self.assertIn(f"{SOURCE} was gone already, an upload that did not complete "
                      f"(state starter)\n", result[1])
        self.assertNotIn("removed ", result[1])
        self.assertEqual(self.hub_files(), self.staged_bytes())


class ReleaseFilesTest(unittest.TestCase):
    def test_a_file_list_without_a_state_or_a_size_or_with_a_name_twice_is_refused(self):
        # One entry lacks its state, one its size, and two entries share a name: each
        # fails the step, so that no check of a rerun runs on a file it cannot judge.
        whole = {"name": PACKAGE, "id": 1, "state": "uploaded", "size": 3,
                 "browser_download_url": "http://127.0.0.1/file"}
        for case, assets, reason in (
                ("no state", [{**whole, "state": None}], "no name, asset ID, state"),
                ("no size", [{key: value for key, value in whole.items() if key != "size"}],
                 "no name, asset ID, state"),
                ("twice", [whole, {**whole, "id": 2}], f"names {PACKAGE} more than once")):
            for private in (False, True):
                with self.subTest(case=case, private=private):
                    with self.assertRaisesRegex(release.StepFailed, reason):
                        release.release_files({"assets": assets}, private)

    def test_the_files_come_in_the_order_of_their_names(self):
        # The list names the package before SHA256SUMS; the files come back by name.
        listed = [{"name": name, "id": number, "state": "uploaded", "size": 1,
                   "browser_download_url": f"http://127.0.0.1/{name}"}
                  for number, name in enumerate((PACKAGE, "SHA256SUMS"), 1)]
        self.assertEqual([item.name for item in release.release_files({"assets": listed},
                                                                      False)],
                         ["SHA256SUMS", PACKAGE])


class VerifyTest(PublishCase):
    def setUp(self):
        super().setUp()
        published = self.release("publish")
        self.assertEqual(published[0], 0, published)
        self.seen = len(self.hub.requests)
        # The run of the release commit has passed, and a newer run of another commit
        # failed: only the first counts.
        self.hub.runs = [{"id": 52, "head_sha": "f" * 40, "status": "completed",
                          "conclusion": "failure"},
                         {"id": 51, "head_sha": self.release_commit, "status": "completed",
                          "conclusion": "success"}]

    def test_verify_of_a_public_repo_reads_the_visibility_and_the_run_with_the_token(self):
        # Right after a publish on a public repo every step passes, in the order the
        # visibility, the files, the tag and the CI state of master. The reads of the
        # visibility and of the run of the release commit are the only requests of
        # verify with a login, and the badge is read too. Then, with the token file
        # gone, verify of the same release fails at the visibility with one line,
        # because it needs the token on a public repo too.
        result = self.release("verify", "0.7.0")
        self.assertEqual(result[0], 0, result)
        for number, name in enumerate(("the visibility", "the published files", "the tag",
                                       "the CI state of master"), 1):
            self.assertIn(f"verify {number}/4: {name}\n", result[1])
        self.assertIn(f"the repo {SLUG} is public\n", result[1])
        self.assertIn(f"run 51 of ci.yml on master, at the commit {self.release_commit}, "
                      f"has the conclusion success\n", result[1])
        with_login = [path for _, path, login in self.hub.requests[self.seen:] if login]
        self.assertEqual(with_login, [f"/repos/{SLUG}",
                                      f"/repos/{SLUG}/actions/workflows/ci.yml/runs"
                                      f"?branch=master&head_sha={self.release_commit}"
                                      f"&per_page=1"])
        self.assertEqual(len(self.hub.asked("/badge.svg", self.seen)), 1)
        (self.home / ".config" / "jig" / f"{PROJECT}-token").unlink()
        self.assert_verify_failed_at("the visibility", "cannot read the token file")

    def test_a_published_file_that_differs_from_the_staged_file_fails_verify(self):
        # The download of SHA256SUMS serves other bytes than the staged file.
        path = f"/{SLUG}/releases/download/{TAG}/SHA256SUMS"
        self.hub.files[path] = b"other sums\n"
        self.assert_verify_failed_at("the published files", "SHA256SUMS")

    def test_a_tag_at_a_commit_that_is_not_the_release_commit_fails_verify(self):
        # The tag on the product's origin is moved to the commit before the release,
        # which names no version: verify fails at the tag.
        self.git("--git-dir", self.origin, "tag", "-f", "-a", TAG, "-m", "moved",
                 f"{self.release_commit}^")
        self.assert_verify_failed_at("the tag", "does not point at the release commit")

    def test_a_failed_run_of_master_passes_only_with_the_record_of_prepare(self):
        # The run of master at the release commit failed. Without the record of
        # prepare --no-ci-block verify fails at the CI state of master; with it, verify
        # exits 0, with the line of the run and the line that names the record.
        self.hub.runs[1]["conclusion"] = "failure"
        run_line = (f"run 51 of ci.yml on master, at the commit {self.release_commit}, "
                    f"has the conclusion failure")
        self.assert_verify_failed_at("the CI state of master", run_line)
        record = self.staging.parent / f"{LINE}.0-ci.txt"
        record.write_text("jig release: CI of abc: no run\n", encoding="utf-8")
        result = self.release("verify", "0.7.0")
        self.assertEqual(result[0], 0, result)
        self.assertIn(f"jig release:   {run_line}\njig release:   verify: CI of master not "
                      f"green, as prepare recorded with --no-ci-block ({record})\n", result[1])

    def test_a_badge_that_does_not_read_passing_fails_verify(self):
        # On a public repo the badge of ci.yml on master reads failing.
        self.hub.badge = BADGE_FAILING
        self.assert_verify_failed_at("the CI state of master", "does not read passing")


@unittest.skipUnless(loopback_works(), "no loopback network for the fake API")
class ReleaseRunWaitTest(unittest.TestCase):
    """The wait of verify for the CI run of the release commit, against the fake API, with
    a clock that moves only when the wait sleeps, so that 20 minutes pass at once."""

    COMMIT = "a" * 40

    def setUp(self):
        self.hub = serve(self, FakeGitHub())
        self.now = 0.0
        self.sleeps = []
        self.said = []
        self.on_sleep = None

    def run_of(self, number, commit, status, conclusion=None):
        return {"id": number, "head_sha": commit, "status": status, "conclusion": conclusion}

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(len(self.sleeps))

    def wait(self, token=TOKEN):
        return release.wait_for_release_run(self.hub.url, SLUG, token, self.COMMIT,
                                            self.said.append, clock=lambda: self.now,
                                            sleep=self.sleep)

    def test_a_completed_run_with_success_at_the_release_commit_passes_at_once(self):
        self.hub.runs = [self.run_of(7, self.COMMIT, "completed", "success")]
        self.assertEqual(self.wait(), f"run 7 of ci.yml on master, at the commit "
                                      f"{self.COMMIT}, has the conclusion success")
        self.assertEqual((self.sleeps, self.said), ([], []))

    def test_a_run_in_progress_passes_once_it_completes_and_a_newer_run_is_not_read(self):
        # A newer run of another commit has completed with success, and the run of the
        # release commit is still in progress: the step waits, with one line, and
        # reads every 30 seconds until the third read finds the run completed.
        other = self.run_of(9, "b" * 40, "completed", "success")
        mine = self.run_of(8, self.COMMIT, "in_progress")
        self.hub.runs = [other, mine]

        def complete(count):
            if count == 2:
                mine.update(status="completed", conclusion="success")

        self.on_sleep = complete
        self.assertEqual(self.wait(), f"run 8 of ci.yml on master, at the commit "
                                      f"{self.COMMIT}, has the conclusion success")
        self.assertEqual(self.sleeps, [30, 30])
        self.assertEqual(self.said, [f"waiting for the CI run of {self.COMMIT}"])

    def test_no_completed_run_for_20_minutes_fails_with_the_line(self):
        # Once with no run of the commit at all, once with every read refused, as with
        # a token that the API does not take: both wait the 20 minutes in reads 30
        # seconds apart, say once that they wait, and fail with the same line.
        self.hub.runs = [self.run_of(9, "b" * 40, "completed", "success")]
        for case, token in (("no run", TOKEN), ("failed reads", "other-token")):
            with self.subTest(case=case):
                self.now, self.sleeps, self.said = 0.0, [], []
                with self.assertRaises(release.StepFailed) as failed:
                    self.wait(token)
                self.assertEqual(str(failed.exception), f"no completed CI run of "
                                                        f"{self.COMMIT} after 20 minutes")
                self.assertEqual(self.sleeps, [30] * 40)
                self.assertEqual(self.said, [f"waiting for the CI run of {self.COMMIT}"])

    def test_no_completed_run_for_20_minutes_passes_verify_with_the_record(self):
        # verify of a private repo whose prepare recorded CI not green: no run of the
        # release commit comes in 20 minutes, and the step of CI ends with the line of
        # that result and the line that names the record, and does not fail.
        releases = pathlib.Path(tempfile.mkdtemp(prefix="jig-test."))
        self.addCleanup(shutil.rmtree, releases, ignore_errors=True)
        record = releases / "0.7.0-ci.txt"
        record.write_text("jig release: CI of abc: no run\n", encoding="utf-8")
        verify = object.__new__(release.Verify)
        verify.__dict__.update(api=self.hub.url, slug=SLUG, token=TOKEN, commit=self.COMMIT,
                               version="0.7.0", releases=releases, private=True,
                               clock=lambda: self.now, sleep=self.sleep, say=self.said.append)
        verify.ci_state()
        self.assertEqual(self.said, [
            f"waiting for the CI run of {self.COMMIT}",
            f"no completed CI run of {self.COMMIT} after 20 minutes",
            f"verify: CI of master not green, as prepare recorded with --no-ci-block "
            f"({record})"])

    def test_a_completed_run_with_failure_fails_at_once(self):
        self.hub.runs = [self.run_of(6, self.COMMIT, "completed", "failure")]
        with self.assertRaises(release.StepFailed) as failed:
            self.wait()
        self.assertEqual(str(failed.exception), f"run 6 of ci.yml on master, at the commit "
                                                f"{self.COMMIT}, has the conclusion failure")
        self.assertEqual((self.sleeps, self.said), ([], []))


@unittest.skipUnless(loopback_works(), "no loopback network for the fake API")
class PrivateReadTest(unittest.TestCase):
    """The reads of a private release, run in this process against the fake GitHub.

    The release v0.7.0 holds the two staged files, and the repo is private, so each
    file can be read only through the release asset API with the token.
    """

    def setUp(self):
        self.hub = serve(self, FakeGitHub())
        self.hub.private = True
        self.hub.make_release(TAG)
        for name, data in sorted(STAGED.items()):
            self.hub.add_file(TAG, name, data)
        self.staged = {name: hashlib.sha256(data).hexdigest() for name, data in STAGED.items()}

    def read_back(self):
        return release.read_back(self.hub.url, SLUG, TAG, self.staged, TOKEN)

    def test_a_file_served_directly_and_one_served_by_a_redirect_are_both_read(self):
        # The asset API answers once with the file itself and once with a redirect to
        # the storage: both give the file's bytes, and the storage got no login.
        for answer in ("direct", "redirect"):
            with self.subTest(answer=answer):
                self.hub.asset_answer = answer
                self.assertEqual(release.read_release_file(self.hub.url, SLUG, 1, TOKEN),
                                 self.hub.files[self.hub.assets[1]])
        self.assertEqual(self.hub.asked("/storage/"), [None])

    def test_a_readback_with_the_staged_files_passes_with_the_token_alone(self):
        # The staged files match the release: the readback passes and names the token,
        # every request to the API carried it, and no download URL was asked.
        self.assertEqual(self.read_back(),
                         "the 2 files of the release match the staged files, read with "
                         "the token")
        self.assertEqual(set(self.hub.asked(f"/repos/{SLUG}/")), {f"Bearer {TOKEN}"})
        self.assertEqual(self.hub.asked("/download/"), [])

    def test_a_file_with_another_hash_fails_the_readback(self):
        # The release holds other bytes for the package than the staged file.
        self.hub.files[self.hub.assets[1]] = b"other bytes\n"
        with self.assertRaisesRegex(release.StepFailed, "read with the token, differs"):
            self.read_back()

    def test_a_file_missing_from_the_release_fails_the_readback(self):
        # The release lacks one of the staged files.
        self.hub.releases[TAG]["assets"].pop()
        with self.assertRaisesRegex(release.StepFailed, "holds .*, the staging directory"):
            self.read_back()

    def test_a_redirect_of_a_request_with_the_token_is_not_followed(self):
        # The API answers the read of the visibility with a redirect elsewhere: the read
        # fails and names the redirect, and its target got no request at all.
        self.hub.repo_answer = "moved"
        with self.assertRaisesRegex(release.StepFailed, "does not follow"):
            release.read_visibility(self.hub.url, SLUG, TOKEN)
        self.assertEqual(self.hub.asked("/moved/"), [])

    def test_the_visibility_reads_true_and_false_with_the_token(self):
        # A private repo reads True, which needs the token, and a public one False.
        self.assertIs(release.read_visibility(self.hub.url, SLUG, TOKEN), True)
        self.hub.private = False
        self.assertIs(release.read_visibility(self.hub.url, SLUG, TOKEN), False)
        self.assertEqual(set(self.hub.asked(f"/repos/{SLUG}")), {f"Bearer {TOKEN}"})

    def test_an_asset_id_that_is_not_a_number_is_refused_before_any_request(self):
        # A file list whose ID would change the path that the token is sent to.
        listed = {"assets": [{"name": "demo-0.7.0.tar.gz", "id": "1/../../../elsewhere"}]}
        with self.assertRaisesRegex(release.StepFailed, "asset ID"):
            release.asset_names(listed, private=True)


class UsageTest(TempTestCase):
    def test_usage_errors_exit_2(self):
        # Each command line is malformed: a missing or unknown part, an option a command
        # does not take, or a version that is not <X>.<Y>.<Z>.
        for args in (["demo"], ["demo", "prepare"], ["demo", "release"],
                     ["demo", "prepare", "--entry"], ["demo", "prepare", "--entry", "e"],
                     ["demo", "prepare", "--entry", "e", "--trailer", ""],
                     ["Bad Name", "prepare", "--entry", "e"], ["demo", "publish", "--wet"],
                     ["demo", "publish", "--dry-run", "--dry-run"], ["demo", "verify"],
                     ["demo", "verify", "1.0"], ["demo", "verify", "1.0.0", "1.0.1"]):
            with self.subTest(args=args):
                result = run([RELEASE, *args], env=self.env())
                self.assertEqual(result.returncode, 2, result)
                self.assertIn("usage:", result.stderr)


if __name__ == "__main__":
    unittest.main()
