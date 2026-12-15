import os
import shutil
import unittest

from tests.support import ROOT, TempTestCase, run

MAKE = shutil.which("make")


class MakeCheckTest(TempTestCase):
    def make_deps(self, *present):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name in present:
            os.symlink(shutil.which(name), bin_dir / name)
        return run([MAKE, "-C", ROOT, "deps"], env=self.env(PATH=str(bin_dir)))

    def test_make_check_fails_when_shellcheck_is_missing(self):
        result = self.make_deps("git", "python3")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("shellcheck is missing", result.stderr)

    def test_make_check_fails_when_python_is_missing(self):
        result = self.make_deps("git", "shellcheck")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("python3 is missing", result.stderr)

    def test_make_check_passes_deps_when_all_are_present(self):
        result = self.make_deps("git", "python3", "shellcheck", "ssh-keygen", "tmux")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_make_check_fails_when_ssh_keygen_is_missing(self):
        result = self.make_deps("git", "python3", "shellcheck", "tmux")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ssh-keygen is missing", result.stderr)

    def test_make_check_fails_when_tmux_is_missing(self):
        result = self.make_deps("git", "python3", "shellcheck", "ssh-keygen")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tmux is missing", result.stderr)

    def test_make_check_runs_every_stage_after_the_dependencies(self):
        text = (ROOT / "Makefile").read_text()
        self.assertIn("\ncheck: deps hook test shellcheck comment-lint\n", text)


# Stands in for python3 in the test target. The version check, python3 -c, exits 1
# when FIXTURE_PYTHON_OLD is 1, as a Python before 3.12 does. Any other call is the
# suite: it writes its arguments into FIXTURE_RECORD and exits with
# FIXTURE_SUITE_EXIT.
FIXTURE_PYTHON = """#!/bin/sh
if [ "$1" = "-c" ]; then
    [ "$FIXTURE_PYTHON_OLD" = 1 ] && exit 1
    exit 0
fi
printf '%s\\n' "$*" > "$FIXTURE_RECORD"
exit "$FIXTURE_SUITE_EXIT"
"""


class TestTargetTest(TempTestCase):
    def make_test(self, old=False, suite_exit=0):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "python3").write_text(FIXTURE_PYTHON)
        (bin_dir / "python3").chmod(0o755)
        self.record = self.tmp / "record.txt"
        return run([MAKE, "-C", ROOT, "test"], env=self.env(
            PATH=str(bin_dir), FIXTURE_RECORD=str(self.record),
            FIXTURE_PYTHON_OLD="1" if old else "0", FIXTURE_SUITE_EXIT=str(suite_exit)))

    def test_the_suite_prints_the_time_of_each_test_without_verbose_output(self):
        # With a Python that has --durations, the suite runs with --durations=0 and
        # without -v, and the target passes.
        result = self.make_test()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.record.read_text(),
                         "-m unittest discover -s tests -t . --durations=0\n")
        self.assertNotIn("missing", result.stdout)

    def test_a_failing_suite_still_fails_the_target(self):
        # The suite exits 1 with the table on, and make fails with it.
        result = self.make_test(suite_exit=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--durations=0", self.record.read_text())

    def test_an_older_python_runs_the_suite_as_before_and_says_the_table_is_missing(self):
        # A Python before 3.12 gets the plain suite, one line that names the missing
        # table, and the exit code of the suite.
        result = self.make_test(old=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.record.read_text(), "-m unittest discover -s tests -t .\n")
        self.assertIn("the table of test times is missing", result.stdout)
        failing = self.make_test(old=True, suite_exit=1)
        self.assertNotEqual(failing.returncode, 0)


class CheckWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()

    def test_the_one_workflow_is_ci_yml_named_ci_as_in_every_new_project(self):
        # jig release verify reads the badge of ci.yml, the file that jig new gives
        # every project, so jig's own workflow has that file name and that name, and
        # no second workflow stands beside it.
        names = sorted(path.name for path in (ROOT / ".github" / "workflows").iterdir())
        self.assertEqual(names, ["ci.yml"])
        self.assertEqual(self.text.splitlines()[0], "name: ci")

    def test_make_check_workflow_runs_on_every_push(self):
        # Every push of a branch, of any name; a push of a tag starts no run.
        self.assertIn("\non:\n  push:\n    branches: ['**']\n", self.text)

    def test_make_check_workflow_runs_in_debian_13(self):
        self.assertIn("container: debian:13\n", self.text)

    def test_make_check_workflow_installs_the_dependencies(self):
        install = next(line for line in self.text.splitlines() if "apt-get install" in line)
        for package in ("git", "make", "python3", "shellcheck", "tmux"):
            self.assertIn(f" {package}", install)

    def test_make_check_workflow_runs_make_check(self):
        self.assertIn("run: make check\n", self.text)

    def test_make_check_workflow_holds_no_secret(self):
        # No stored secret of the repo goes into the workflow. The one token in it
        # is the run's own, which GitHub makes for each run with only the
        # permissions the workflow names, and only the lookup on master gets it.
        self.assertNotIn("secrets.", self.text)
        self.assertEqual(self.text.count("github.token"), 1)
        self.assertIn("\n          RUN_TOKEN: ${{ github.token }}\n", self.text)


if __name__ == "__main__":
    unittest.main()
