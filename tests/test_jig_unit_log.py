import os
import subprocess
import sys
import unittest
from unittest import mock

from tests.support import ROOT, TempTestCase, git_ok

sys.path.insert(0, str(ROOT / "lib"))

import jig_unit_log  # noqa: E402

TIME = "2026-12-27T21:00:00-08:00"
HEAD = "0123456789abcdef0123456789abcdef01234567"
LOG = "impl/log/status.log"


class LineTest(unittest.TestCase):

    def test_a_start_line_and_an_end_line_parse_back_to_their_parts(self):
        start = jig_unit_log.parse_line(jig_unit_log.start_line(TIME, "u1", HEAD))
        self.assertEqual(start[:5], (TIME, "u1", "start", "started", HEAD))
        end = jig_unit_log.parse_line(jig_unit_log.end_line(TIME, "u1", "OK", HEAD))
        self.assertEqual(end[:5], (TIME, "u1", "end", "OK", HEAD))
        self.assertEqual(end.line, f"{TIME} u1 end OK {HEAD}")

    def test_a_status_of_two_words_keeps_both_and_the_commit_stays_last(self):
        line = jig_unit_log.end_line(TIME, "u1", "NEEDS ERIC", HEAD)
        entry = jig_unit_log.parse_line(line)
        self.assertEqual((entry.status, entry.commit), ("NEEDS ERIC", HEAD))

    def test_a_short_line_a_blank_line_and_another_third_field_give_no_entry(self):
        for line in (f"{TIME} u1 start", "", "   ", f"{TIME} u1 stop OK {HEAD}"):
            with self.subTest(line=line):
                self.assertIsNone(jig_unit_log.parse_line(line))

    def test_the_status_word_is_the_text_before_the_first_colon(self):
        self.assertEqual(jig_unit_log.status_word("NEEDS SPEC: IQ-3"), "NEEDS SPEC")
        self.assertEqual(jig_unit_log.status_word("OK"), "OK")
        self.assertEqual(jig_unit_log.status_word(" STOPPED : a: b"), "STOPPED")


class HistoryCase(TempTestCase):
    """A clone of a bare origin; each test builds the history it needs."""

    def setUp(self):
        super().setUp()
        self.origin = self.tmp / "origin.git"
        git_ok(self.env(), "init", "-q", "--bare", "-b", "master", self.origin)
        self.clone = self.git_init(self.tmp / "clone")
        git_ok(self.env(), "-C", self.clone, "remote", "add", "origin", self.origin)
        self.commit("first")
        git_ok(self.env(), "-C", self.clone, "push", "-q", "-u", "origin", "master")
        # The module runs git with the environment of this process; the fixture's own
        # HOME keeps the account's git config out of it.
        patched = mock.patch.dict(os.environ, self.env(), clear=True)
        patched.start()
        self.addCleanup(patched.stop)

    def commit(self, subject):
        git_ok(self.env(), "-C", self.clone, "commit", "-q", "--no-verify", "--allow-empty",
               "-m", subject)

    def write_log(self, *lines):
        """Commit status.log with these lines, as the newest commit."""
        path = self.clone / LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        git_ok(self.env(), "-C", self.clone, "add", LOG)
        self.commit("status: lines")

    def git(self, *args):
        return git_ok(self.env(), "-C", self.clone, *args).strip()


class RunTest(HistoryCase):

    def test_run_of_and_reported_runs_agree_on_each_history(self):
        # Four units with the histories (start, log), (start, log, start), (start) and
        # no commit at all, interleaved in one history; the two readers, a walk of the
        # subjects and ranges of commits, must say the same of each.
        for subject in ("status: a1 start", "status: a2 start", "status: a3 start",
                        "log: a1", "log: a2", "status: a2 start"):
            self.commit(subject)
        reported = jig_unit_log.reported_runs(self.clone, "HEAD", ["a1", "a2", "a3", "a4"])
        self.assertEqual(reported, {"a1"})
        for unit in ("a1", "a2", "a3", "a4"):
            with self.subTest(unit=unit):
                started, logged = jig_unit_log.run_of(self.clone, "HEAD", unit)
                self.assertEqual(logged is not None, unit in reported)
                self.assertEqual(started is not None, unit != "a4")

    def test_run_of_gives_the_newest_start_and_the_report_after_it(self):
        self.commit("status: a1 start")
        self.commit("log: a1")
        self.commit("status: a1 start")
        newest = self.git("rev-parse", "HEAD")
        self.commit("log: a1")
        logged = self.git("rev-parse", "HEAD")
        self.assertEqual(jig_unit_log.run_of(self.clone, "HEAD", "a1"), (newest, logged))

    def test_filled_names_only_a_report_commit_after_the_log_commit(self):
        self.commit("report: a1")
        self.commit("log: a1")
        logged = self.git("rev-parse", "HEAD")
        self.assertIsNone(jig_unit_log.filled(self.clone, "HEAD", "a1", logged))
        self.commit("report: a1")
        self.assertEqual(jig_unit_log.filled(self.clone, "HEAD", "a1", logged),
                         self.git("rev-parse", "HEAD"))


class ClosedOkTest(HistoryCase):

    def closed_ok(self, *subjects, lines):
        for subject in subjects:
            self.commit(subject)
        self.write_log(*lines)
        return jig_unit_log.closed_ok(self.clone, "HEAD", "a1")

    def test_an_ok_end_line_with_a_report_commit_after_the_newest_log_is_closed_ok(self):
        self.assertTrue(self.closed_ok(
            "log: a1", "report: a1",
            lines=[jig_unit_log.start_line(TIME, "a1", HEAD),
                   jig_unit_log.end_line(TIME, "a1", "OK", HEAD)]))

    def test_each_case_that_is_not_closed_ok(self):
        start = jig_unit_log.start_line(TIME, "a1", HEAD)
        ok_end = jig_unit_log.end_line(TIME, "a1", "OK", HEAD)
        cases = {
            "no report commit": (("log: a1",), [start, ok_end]),
            "the report commit is older than the newest log":
                (("log: a1", "report: a1", "log: a1"), [start, ok_end]),
            "the end line says STOPPED":
                (("log: a1", "report: a1"), [start, jig_unit_log.end_line(TIME, "a1",
                                                                          "STOPPED", HEAD)]),
            "a start after the OK end": (("log: a1", "report: a1"), [start, ok_end, start]),
            "no line of the unit": (("log: a1", "report: a1"),
                                    [jig_unit_log.end_line(TIME, "a2", "OK", HEAD)]),
        }
        for name, (subjects, lines) in cases.items():
            with self.subTest(case=name):
                self.git("reset", "-q", "--hard", "origin/master")
                self.assertFalse(self.closed_ok(*subjects, lines=lines))


class AppendTest(HistoryCase):

    def line(self):
        return jig_unit_log.start_line(TIME, "a1", HEAD)

    def append(self):
        return jig_unit_log.append(self.clone, "master", self.line(), "status: a1 start",
                                   "Co-Authored-By: Claude <noreply@anthropic.com>")

    def refuse_commits(self):
        hook = self.clone / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        return hook

    def test_append_commits_the_line_alone_and_pushes_it(self):
        self.write_log(jig_unit_log.end_line(TIME, "a0", "OK", HEAD))
        git_ok(self.env(), "-C", self.clone, "push", "-q", "origin", "master")
        (self.clone / "other.txt").write_text("not mine\n", encoding="utf-8")
        self.assertIsNone(self.append())
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/master"))
        self.assertEqual(self.git("show", "--name-only", "--format=%s", "HEAD").splitlines(),
                         ["status: a1 start", "", LOG])
        entries = jig_unit_log.read(self.clone, "origin/master")
        self.assertEqual([entry.line for entry in entries][-1], self.line())
        self.assertTrue((self.clone / "other.txt").exists())

    def test_a_failed_commit_leaves_the_log_as_it_was_and_the_next_append_adds_one_line(self):
        old = jig_unit_log.end_line(TIME, "a0", "OK", HEAD)
        self.write_log(old)
        git_ok(self.env(), "-C", self.clone, "push", "-q", "origin", "master")
        head = self.git("rev-parse", "HEAD")
        hook = self.refuse_commits()
        failure = self.append()
        self.assertEqual(failure.step, jig_unit_log.COMMIT)
        self.assertIn(f"cannot commit {LOG}", failure.detail)
        self.assertEqual(self.git("status", "--porcelain", "--", LOG), "")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        hook.unlink()
        self.assertIsNone(self.append())
        self.assertEqual(self.git("show", f"origin/master:{LOG}").splitlines(),
                         [old, self.line()])

    def test_a_failed_first_commit_leaves_no_log_file_and_nothing_staged(self):
        self.refuse_commits()
        failure = self.append()
        self.assertEqual(failure.step, jig_unit_log.COMMIT)
        self.assertFalse((self.clone / LOG).exists())
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_a_failed_git_add_alone_still_commits_and_pushes_the_line(self):
        # Only git add fails, as when another git command holds the index for that
        # moment; the commit of the known file works all the same. append then pushes
        # it: origin gets the line, and the clone is at origin with a clean file.
        old = jig_unit_log.end_line(TIME, "a0", "OK", HEAD)
        self.write_log(old)
        git_ok(self.env(), "-C", self.clone, "push", "-q", "origin", "master")
        real = jig_unit_log.jig_push.git

        def add_fails(clone, *args):
            if args[0] == "add":
                return subprocess.CompletedProcess(args, 128, "", "fatal: index.lock exists")
            return real(clone, *args)

        with mock.patch.object(jig_unit_log.jig_push, "git", add_fails):
            self.assertIsNone(self.append())
        self.assertEqual(self.git("show", f"origin/master:{LOG}").splitlines(),
                         [old, self.line()])
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/master"))
        self.assertEqual(self.git("status", "--porcelain", "--", LOG), "")

    def test_a_failed_commit_whose_reset_fails_too_says_that_the_index_holds_the_line(self):
        # The commit is refused and the git reset after it fails as well: the failure
        # names both, so that the caller does not take the index for clean.
        self.write_log(jig_unit_log.end_line(TIME, "a0", "OK", HEAD))
        self.refuse_commits()
        real = jig_unit_log.jig_push.git

        def reset_fails(clone, *args):
            if args[0] == "reset":
                return subprocess.CompletedProcess(args, 128, "", "fatal: index.lock exists")
            return real(clone, *args)

        with mock.patch.object(jig_unit_log.jig_push, "git", reset_fails):
            failure = self.append()
        self.assertEqual(failure.step, jig_unit_log.COMMIT)
        self.assertIn(f"cannot commit {LOG}", failure.detail)
        self.assertIn("its index entry still holds the line: fatal: index.lock exists",
                      failure.detail)

    def test_a_refused_push_takes_the_commit_and_the_line_back(self):
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        head = self.git("rev-parse", "HEAD")
        failure = self.append()
        self.assertEqual(failure.step, jig_unit_log.PUSH)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("status", "--porcelain"), "")


if __name__ == "__main__":
    unittest.main()
