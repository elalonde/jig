"""Tests of jig readback, which keeps the readback of a block that runs in plain bash.

Each test points JIG_SRV at a fixture root in its own temporary folder, so no test
reads or writes a real out directory.
"""

import os
import pty
import signal
import subprocess
import unittest

from tests.support import COMMAND_LIMIT, ROOT, TempTestCase, clean_env, run, wait_for
from tests.test_jig_orch import PROJECT, OrchTestCase

TOOL = ROOT / "libexec" / "jig-readback"
JIG_RUN = ROOT / "libexec" / "jig-run"
TEMPLATE = ROOT / "templates" / "new" / "dev" / "impl" / "orch" / "ORCHESTRATOR.md"
TERMINAL_LINE = "jig readback: stdin is a terminal; send the readback with a pipe"


class ReadbackCase(TempTestCase):
    def setUp(self):
        super().setUp()
        self.srv = self.tmp / "srv"
        self.srv.mkdir()

    def readback(self, *args, stdin=""):
        # Text on stdin always, so the tool reads a pipe and never the terminal of the
        # test run.
        return run([TOOL, *args], env=self.env(JIG_SRV=str(self.srv)), cwd=self.tmp,
                   stdin=stdin)

    def out(self, project="p1"):
        return self.srv / "out" / project

    def files(self, project="p1"):
        """Return the names in the out directory of the project, dot names too."""
        folder = self.out(project)
        return sorted(os.listdir(folder)) if folder.is_dir() else []


class ReadbackWriteTest(ReadbackCase):
    def test_stdin_becomes_the_readback_and_no_dot_file_stays(self):
        # A pipe with one step line: the file of the readback holds that line, and the
        # dot name that the text went to first is gone.
        result = self.readback("p1", "b1", stdin="step 1: exit 0\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.out() / "b1.txt").read_text(encoding="utf-8"),
                         "step 1: exit 0\n")
        self.assertEqual(self.files(), ["b1.txt"])

    def test_a_second_readback_replaces_the_first_as_a_new_file(self):
        # The supervisor announces a readback again only for a new file, so a block run
        # twice must leave a file with a new inode and the second text.
        self.readback("p1", "b1", stdin="step 1: exit 0\n")
        first = (self.out() / "b1.txt").stat().st_ino
        result = self.readback("p1", "b1", stdin="step 1: exit 1\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.out() / "b1.txt").read_text(encoding="utf-8"),
                         "step 1: exit 1\n")
        self.assertNotEqual((self.out() / "b1.txt").stat().st_ino, first)
        self.assertEqual(self.files(), ["b1.txt"])

    def test_an_empty_stdin_gives_an_empty_readback(self):
        result = self.readback("p1", "b1", stdin="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.out() / "b1.txt").read_text(encoding="utf-8"), "")

    def test_the_readback_gets_the_mode_of_the_umask_as_with_jig_run(self):
        # jig run creates its readback through the shell, so the umask of the account
        # decides its mode; a readback sent by a block must be as readable.
        result = run(["sh", "-c", f"umask 027; exec '{TOOL}' p1 b1"],
                     env=self.env(JIG_SRV=str(self.srv)), stdin="x\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.out() / "b1.txt").stat().st_mode & 0o777, 0o640)


class ReadbackRefusalTest(ReadbackCase):
    def assert_refused(self, result, words):
        """The tool exits 1 with one line on stderr that holds the words."""
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertIn(words, result.stderr)

    def test_a_bad_project_or_id_is_refused_and_writes_nothing(self):
        # A slash or a leading dot could put the file outside the project's out folder.
        for project, block, named in (("P/1", "b1", "bad project: P/1"),
                                      ("p1", "../b1", "bad ID: ../b1")):
            with self.subTest(project=project, block=block):
                self.assert_refused(self.readback(project, block, stdin="x\n"), named)
        self.assertEqual(list(self.srv.rglob("*")), [])

    def test_it_refuses_the_names_that_jig_run_refuses_and_takes_those_it_takes(self):
        # Both tools name the same readback file, so a name that one of them accepts
        # and the other refuses would leave a block with no way to its readback. jig
        # run refuses a bad name before it looks for the block, so a missing block
        # tells an accepted name from a refused one.
        names = [("P1", "b1"), ("-p", "b1"), (".p", "b1"), ("p1", "-b"), ("p1", ".b"),
                 ("p1", "b/1"), ("p 1", "b1"), ("p1", "b 1"), ("p1", ""),
                 ("p1", "B1.x"), ("p.1_x-y", "b1")]
        env = self.env(JIG_SRV=str(self.srv))
        for project, block in names:
            with self.subTest(project=project, block=block):
                ran = run([JIG_RUN, project, block, "00000000"], env=env, stdin="")
                kept = self.readback(project, block, stdin="x\n")
                run_refused = "bad project" in ran.stderr or "bad ID" in ran.stderr
                self.assertEqual(kept.returncode != 0, run_refused,
                                 f"jig run: {ran.stderr} jig readback: {kept.stderr}")

    def test_a_stdin_that_is_a_terminal_is_refused(self):
        # A person who types the command with no pipe gets the line at once, not a
        # command that waits for input.
        main, other = pty.openpty()
        self.addCleanup(os.close, main)
        try:
            result = subprocess.run([str(TOOL), "p1", "b1"], stdin=other,
                                    capture_output=True, text=True, timeout=COMMAND_LIMIT,
                                    env=clean_env(HOME=str(self.home), JIG_SRV=str(self.srv)),
                                    check=False)
        finally:
            os.close(other)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, TERMINAL_LINE + "\n")
        self.assertEqual(self.files(), [])

    @unittest.skipIf(os.geteuid() == 0, "root writes in a directory of any mode")
    def test_an_out_folder_that_cannot_be_written_is_refused_with_its_path(self):
        self.out().mkdir(parents=True)
        self.out().chmod(0o555)
        self.addCleanup(self.out().chmod, 0o755)
        result = self.readback("p1", "b1", stdin="step 1: exit 0\n")
        self.assert_refused(result, str(self.out()))
        self.assertEqual(self.files(), [])

    def test_a_dot_name_that_cannot_be_written_is_refused_with_its_path(self):
        # A directory in the place of the dot name stops the write for any account, root
        # too; the refusal names the path, and no readback appears.
        (self.out() / ".b1.txt").mkdir(parents=True)
        result = self.readback("p1", "b1", stdin="step 1: exit 0\n")
        self.assert_refused(result, str(self.out() / ".b1.txt"))
        self.assertFalse((self.out() / "b1.txt").exists())

    def test_a_wrong_count_of_arguments_is_a_usage_error(self):
        for args in (("p1",), ("p1", "b1", "extra")):
            with self.subTest(args=args):
                result = self.readback(*args, stdin="x\n")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage: jig readback <project> <ID>", result.stderr)
        self.assertEqual(list(self.srv.rglob("*")), [])


# A block in the frame that the ORCHESTRATOR.md template gives: each step appends its
# name and exit code to the step file, and the trap on EXIT sends that file to jig
# readback. Its second step exits 3, so set -e ends the block early.
FRAME = """set -e
steps=$(mktemp)
trap 'code=$?; set +e; echo "exit: $code" >>"$steps"
  @TOOL@ p1 b1 <"$steps"; rm -f -- "$steps"
  exit "$code"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
step() {
  local code=0
  "${@:2}" || code=$?
  echo "$1: exit $code" >>"$steps"
  return "$code"
}
"""

BLOCK = FRAME + """step "step 1" true
step "step 2" sh -c 'exit 3'
step "step 3" true
"""

# The second step writes the file named by @STARTED@ and then sleeps, so that a test
# knows when it is inside a command that a Ctrl-C ends.
SLEEPING_BLOCK = FRAME + """step "step 1" true
step "step 2" sh -c ': >"$0"; exec sleep 60' @STARTED@
step "step 3" true
"""


class ReadbackBlockTest(ReadbackCase):
    def test_a_block_that_fails_at_its_second_step_still_sends_its_readback(self):
        # The block exits 3 at its second step; the readback holds both steps that ran,
        # in order, and the exit code that ended the block, and no line of the third.
        block = self.tmp / "b1.sh"
        block.write_text(BLOCK.replace("@TOOL@", f"'{TOOL}'"), encoding="utf-8")
        result = run(["bash", block], env=self.env(JIG_SRV=str(self.srv)), stdin="")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual((self.out() / "b1.txt").read_text(encoding="utf-8"),
                         "step 1: exit 0\nstep 2: exit 3\nexit: 3\n")

    def test_a_ctrl_c_in_a_step_gives_a_readback_with_exit_130(self):
        # The block is stopped by SIGINT to its process group, as a Ctrl-C in Eric's
        # terminal sends it, while its second step sleeps. The block exits 130, and the
        # readback holds the first step and exit 130, never the 0 of the last command
        # that ended before the signal.
        block = self.tmp / "b1.sh"
        started = self.tmp / "started"
        block.write_text(SLEEPING_BLOCK.replace("@TOOL@", f"'{TOOL}'")
                         .replace("@STARTED@", f"'{started}'"), encoding="utf-8")
        process = subprocess.Popen(["bash", str(block)], env=self.env(JIG_SRV=str(self.srv)),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(self.end_group, process)
        if not wait_for(started.exists):
            self.fail("the second step of the block never started")
        os.killpg(process.pid, signal.SIGINT)
        _, stderr = process.communicate(timeout=COMMAND_LIMIT)
        self.assertEqual(process.returncode, 130, stderr)
        self.assertEqual((self.out() / "b1.txt").read_text(encoding="utf-8"),
                         "step 1: exit 0\nexit: 130\n")

    @staticmethod
    def end_group(process):
        """Kill the block's process group when a failed test left it running."""
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

    def test_the_template_gives_the_frame_of_the_block(self):
        # The fixture frame above is the template's frame; if the template's frame
        # changes, this test must change with it, so that the tests still run it.
        template = TEMPLATE.read_text(encoding="utf-8")
        frame = FRAME.replace("@TOOL@ p1 b1", "jig readback @PROJECT@ <ID>")
        indented = "".join(f"  {line}\n" for line in frame.splitlines())
        self.assertIn(indented, template)


class ReadbackAnnouncedTest(OrchTestCase):
    def test_the_supervisor_announces_a_readback_that_jig_readback_wrote(self):
        # The supervisor's loop runs with the fixture root; a readback sent through jig
        # readback gets the same line as one that jig run wrote.
        self.start()
        result = run([TOOL, PROJECT, "b1"], env=self.base_env(), stdin="step 1: exit 0\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.until(lambda: "readback: b1" in self.events(), what="the readback line")


if __name__ == "__main__":
    unittest.main()
