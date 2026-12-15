"""tools/run-tests: the modules of a suite run side by side and give one result.

Each test writes fixture test modules into a folder of its own and points the runner at
that folder, so the runner never runs jig's own suite here. The fixture modules leave
marks in the folder that MARKS names, which tell the test when each of them ran.
"""

import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import unittest

from tests.support import BUSY_DELAY, LIMIT, ROOT, TempTestCase, run, wait_for

RUNNER = ROOT / "tools" / "run-tests"

# The time limit, in whole seconds, that a test gives a module which hangs. The module
# starts three processes before it hangs, and a busy host can delay each of them.
HANG_LIMIT = 3 * BUSY_DELAY + 1

HEAD = """import json, os, pathlib, signal, subprocess, sys, time, unittest
MARKS = pathlib.Path(os.environ["MARKS"])


"""

PASSES = HEAD + """class PassTest(unittest.TestCase):
    def test_passes(self):
        (MARKS / "ran").touch()
"""

ONE_OF_TWO_FAILS = HEAD + """class MixedTest(unittest.TestCase):
    def test_is_good(self):
        pass

    def test_is_bad(self):
        self.assertEqual(1, 2)
"""

# Passes only while the module that leaves the other mark runs at the same time, or ran
# before it; two modules that wait for each other pass only side by side.
MEETS = HEAD + f"""class MeetTest(unittest.TestCase):
    def test_meets_the_other(self):
        (MARKS / "@OWN@").touch()
        deadline = time.monotonic() + {LIMIT}
        while not (MARKS / "@OTHER@").exists():
            self.assertLess(time.monotonic(), deadline, "the other module never came")
            time.sleep(0.05)
"""

# Writes when it starts and ends. It runs long enough that a module started at the same
# time writes its start before this end.
SPANS = HEAD + """class SpanTest(unittest.TestCase):
    def test_writes_its_start_and_its_end(self):
        for word in ("start", "end"):
            with open(MARKS / "spans", "a") as spans:
                spans.write(f"{word} @OWN@\\n")
            if word == "start":
                time.sleep(1)
"""

# Never ends by itself, and has two children: one that left the process group, as a tmux
# server does, and one that ignores SIGTERM. It writes the three process IDs once both
# children run.
HANGS = HEAD + """class HangTest(unittest.TestCase):
    def test_hangs(self):
        away = subprocess.Popen(["sleep", "300"], start_new_session=True)
        deaf = subprocess.Popen(
            [sys.executable, "-c", "import signal, time; "
             "signal.signal(signal.SIGTERM, signal.SIG_IGN); print('deaf', flush=True); "
             "time.sleep(300)"], stdout=subprocess.PIPE)
        deaf.stdout.readline()
        part = MARKS / "@OWN@.part"
        part.write_text(json.dumps([os.getpid(), away.pid, deaf.pid]))
        part.rename(MARKS / "@OWN@.pids")
        time.sleep(300)
"""


def lives(pid):
    """Tell whether a process runs; one that ended and waits to be reaped does not."""
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


class RunTestsCase(TempTestCase):
    def setUp(self):
        super().setUp()
        self.suite = self.tmp / "suite"
        (self.suite / "tests").mkdir(parents=True)
        (self.suite / "tests" / "__init__.py").touch()
        self.marks = self.tmp / "marks"
        self.marks.mkdir()

    def module(self, name, text, **words):
        for word, value in words.items():
            text = text.replace(f"@{word}@", value)
        (self.suite / "tests" / f"{name}.py").write_text(text, encoding="utf-8")

    def suite_env(self, workers=None):
        env = self.env(MARKS=str(self.marks))
        if workers is not None:
            env["JIG_TEST_WORKERS"] = str(workers)
        return env

    def command(self, *options):
        return [str(RUNNER), "--root", str(self.suite), *options]

    def run_tests(self, *options, workers=2):
        return run(self.command(*options), env=self.suite_env(workers))

    def result_lines(self, result):
        """Return what the runner prints after the line with the number of tests."""
        return re.split(r"^Ran \d+ tests in .*\n\n", result.stdout,
                        flags=re.MULTILINE)[-1].splitlines()

    def pids(self, *names):
        """Wait until these hanging modules run, and return all their process IDs."""
        files = [self.marks / f"{name}.pids" for name in names]
        self.assertTrue(wait_for(lambda: all(path.exists() for path in files)),
                        "a fixture module did not start")
        found = [pid for path in files for pid in json.loads(path.read_text())]
        self.addCleanup(self.kill_left, found)
        return found

    def kill_left(self, pids):
        for pid in pids:
            if lives(pid):
                os.kill(pid, signal.SIGKILL)


class ResultTest(RunTestsCase):
    def test_a_failing_test_beside_passing_modules_fails_the_run_and_is_named(self):
        # One test of three modules fails: exit 1, with the full name of that test
        # between the number of tests and the result.
        self.module("test_one", PASSES)
        self.module("test_two", ONE_OF_TWO_FAILS)
        self.module("test_zoo", PASSES)
        result = self.run_tests()
        self.assertEqual(result.returncode, 1, repr(result))
        self.assertIn("\nRan 4 tests in ", result.stdout)
        self.assertEqual(self.result_lines(result), [
            "FAIL: test_is_bad (tests.test_two.MixedTest.test_is_bad)",
            "FAILED (failures=1)"])

    def test_passing_modules_with_a_skipped_test_pass(self):
        # A skipped test is counted and is no failure. A file that is not named
        # test_*.py is no part of the suite, so its broken text does no harm.
        self.module("test_one", PASSES)
        self.module("test_two", PASSES.replace('(MARKS / "ran").touch()',
                                               'self.skipTest("not here")'))
        self.module("real_one", "this is no Python\n")
        result = self.run_tests()
        self.assertEqual(result.returncode, 0, repr(result))
        self.assertIn("\nRan 2 tests in ", result.stdout)
        self.assertEqual(self.result_lines(result), ["OK (skipped=1)"])

    def test_a_module_that_fails_as_a_whole_is_named_with_the_reason(self):
        # Two modules cannot be loaded, one for a missing import and one for its
        # syntax. One exits by itself with 3, one is killed, and one exits with 0 before
        # its tests are over, which must not pass for a good result.
        self.module("test_a_import", "import no_such_module_at_all\n")
        self.module("test_b_syntax", "this is no Python\n")
        self.module("test_c_three", PASSES.replace("(MARKS", "os._exit(3); (MARKS"))
        self.module("test_d_killed", PASSES.replace(
            "(MARKS", "os.kill(os.getpid(), signal.SIGKILL); (MARKS"))
        self.module("test_e_zero", PASSES.replace("(MARKS", "os._exit(0); (MARKS"))
        self.module("test_f_good", PASSES)
        result = self.run_tests()
        self.assertEqual(result.returncode, 1, repr(result))
        self.assertIn("\nRan 1 tests in ", result.stdout)
        self.assertEqual(self.result_lines(result), [
            "ERROR: tests.test_a_import: cannot load",
            "ERROR: tests.test_b_syntax: cannot load",
            "ERROR: tests.test_c_three: exit 3",
            "ERROR: tests.test_d_killed: exit 137",
            "ERROR: tests.test_e_zero: exit 0",
            "FAILED (errors=5)"])

    def test_a_folder_with_no_test_module_is_an_error(self):
        # A suite that lost all its modules must not pass.
        result = self.run_tests()
        self.assertEqual(result.returncode, 2, repr(result))
        self.assertIn("no test module", result.stderr)


class OutputTest(RunTestsCase):
    def test_the_output_of_each_module_stays_in_one_piece_under_its_name(self):
        # Two modules write to stdout and stderr in turns, at the same time. Each piece
        # of the output starts with the name of one module and holds only its lines.
        talks = HEAD + """class TalkTest(unittest.TestCase):
    def test_talks(self):
        for count in range(10):
            print("@OWN@ out", flush=True)
            print("@OWN@ err", file=sys.stderr, flush=True)
            time.sleep(0.02)
"""
        self.module("test_one", talks, OWN="one")
        self.module("test_two", talks, OWN="two")
        result = self.run_tests()
        self.assertEqual(result.returncode, 0, repr(result))
        for own, other in (("one", "two"), ("two", "one")):
            piece = result.stdout.split(f"run-tests: tests.test_{own}\n")[1]
            piece = piece.split("run-tests: ")[0]
            self.assertEqual(piece.count(f"{own} out\n{own} err\n"), 10)
            self.assertNotIn(f"{other} out", piece)

    @unittest.skipUnless(sys.version_info >= (3, 12), "this Python cannot time a test")
    def test_one_table_holds_the_tests_of_every_module_the_slowest_first(self):
        # The slowest and the third test are in one module and the second is in another,
        # so a table that only joined the tables of the modules would be out of order.
        # The table stands once, before the number of tests, which is the sum. The test
        # that does not sleep is left out, and a line says so; only a busy host can make
        # it take 0.001 s or more, and then it is in the table and the line is not. The
        # test reads the order from the times in the table, which no load changes.
        sleeps = HEAD + """class SleepTest(unittest.TestCase):
"""
        test = """    def test_sleeps_{0}(self):
        time.sleep({0} / 10)
"""
        self.module("test_one", sleeps + test.format(9) + test.format(1))
        self.module("test_two", sleeps + test.format(5) + test.format(0))
        result = self.run_tests()
        self.assertEqual(result.returncode, 0, repr(result))
        self.assertEqual(result.stdout.count("Slowest test durations"), 1)
        rule = "-" * 70 + "\n"
        table = result.stdout.split("Slowest test durations\n" + rule)[1]
        table, rest = table.split("\n" + rule)
        self.assertTrue(rest.startswith("Ran 4 tests in "), repr(rest))
        rows = re.findall(r"^(\d+\.\d{3})s +(\S.*)$", table, re.MULTILINE)
        times = [float(seconds) for seconds, _ in rows]
        self.assertEqual(times, sorted(times, reverse=True))
        names = {name for _, name in rows}
        quick = "test_sleeps_0 (tests.test_two.SleepTest.test_sleeps_0)"
        self.assertEqual(names - {quick}, {
            "test_sleeps_9 (tests.test_one.SleepTest.test_sleeps_9)",
            "test_sleeps_5 (tests.test_two.SleepTest.test_sleeps_5)",
            "test_sleeps_1 (tests.test_one.SleepTest.test_sleeps_1)"})
        hidden = "\n(durations < 0.001s were hidden; use -v to show these durations)"
        self.assertNotEqual(quick in names, hidden in table, repr(table))

    def test_an_older_python_says_that_the_table_is_missing(self):
        # A Python before 3.12 cannot time a test. The runner, told that it runs on such
        # a Python, runs the suite without the table and says so in its place.
        self.module("test_one", PASSES)
        old = ("import runpy, sys; sys.version_info = (3, 11); sys.argv = sys.argv[1:]; "
               "runpy.run_path(sys.argv[0], run_name='__main__')")
        result = run([sys.executable, "-c", old, *self.command()], env=self.suite_env(1))
        self.assertEqual(result.returncode, 0, repr(result))
        self.assertNotIn("Slowest test durations", result.stdout)
        self.assertIn("\nmake: this Python cannot time each test, so the table of test times "
                      "is missing\n" + "-" * 70 + "\nRan 1 tests in ", result.stdout)


class WorkersTest(RunTestsCase):
    def first_line(self, *options, workers=None):
        result = self.run_tests(*options, workers=workers)
        self.assertEqual(result.returncode, 0, repr(result))
        return result.stdout.splitlines()[0]

    def test_two_workers_run_two_modules_at_one_time(self):
        # Each module waits for the mark of the other, so both pass only side by side.
        self.module("test_one", MEETS, OWN="one", OTHER="two")
        self.module("test_two", MEETS, OWN="two", OTHER="one")
        result = self.run_tests(workers=2)
        self.assertEqual(result.returncode, 0, repr(result))

    def test_one_worker_runs_one_module_after_the_other_in_name_order(self):
        # The marks of the start and the end of the two modules do not overlap.
        self.module("test_two", SPANS, OWN="two")
        self.module("test_one", SPANS, OWN="one")
        result = self.run_tests(workers=1)
        self.assertEqual(result.returncode, 0, repr(result))
        self.assertEqual((self.marks / "spans").read_text().splitlines(),
                         ["start one", "end one", "start two", "end two"])

    def test_a_module_that_must_run_alone_meets_no_other_module(self):
        # Of four modules with four workers, the first and the third by name must run
        # alone: they run last, after both others ended, and one after the other.
        for name in ("a", "b", "c", "d"):
            self.module(f"test_{name}", SPANS, OWN=name)
        result = self.run_tests("--alone", "tests.test_a", "--alone", "tests.test_c",
                                workers=4)
        self.assertEqual(result.returncode, 0, repr(result))
        spans = (self.marks / "spans").read_text().splitlines()
        self.assertEqual(sorted(spans[:4]), ["end b", "end d", "start b", "start d"])
        self.assertEqual(spans[4:], ["start a", "end a", "start c", "end c"])

    def test_the_number_of_workers_is_the_cpu_count_minus_the_load_rounded_up(self):
        # The load file has the form of /proc/loadavg. The result is at most 4, so that
        # an idle host keeps some CPUs free, and at least 1 on a busy one.
        self.module("test_one", PASSES)
        load_file = self.tmp / "loadavg"
        for cpus, load, workers in ((4, "0.30", 3), (4, "2.00", 2), (6, "0.00", 4),
                                    (16, "1.50", 4), (6, "5.01", 1), (2, "9.70", 1)):
            with self.subTest(cpus=cpus, load=load):
                load_file.write_text(f"{load} 7.00 8.00 1/234 5678\n")
                self.assertEqual(
                    self.first_line("--load-file", str(load_file), "--cpus", str(cpus)),
                    f"run-tests: {workers} workers, {cpus} CPUs, load {load}")

    def test_a_load_that_cannot_be_read_counts_as_none(self):
        # The load file does not exist, so all 3 CPUs count as free. The CPU count is
        # otherwise the one that the system lets this process use.
        self.module("test_one", PASSES)
        missing = str(self.tmp / "no-such-file")
        self.assertEqual(self.first_line("--load-file", missing, "--cpus", "3"),
                         "run-tests: 3 workers, 3 CPUs, load unknown")
        self.assertIn(f" workers, {len(os.sched_getaffinity(0))} CPUs, load unknown",
                      self.first_line("--load-file", missing))

    def test_the_variable_sets_the_number_of_workers_and_the_load_is_not_read(self):
        # The variable may ask for more than 4 workers and more than there are CPUs.
        self.module("test_one", PASSES)
        load_file = self.tmp / "loadavg"
        load_file.write_text("0.30 7.00 8.00 1/234 5678\n")
        self.assertEqual(
            self.first_line("--load-file", str(load_file), "--cpus", "4", workers=7),
            "run-tests: 7 workers, 4 CPUs, load not read")

    def test_a_variable_that_is_no_whole_number_of_1_or_more_starts_nothing(self):
        # Exit 2 with one line that names the variable, and the module leaves no mark.
        self.module("test_one", PASSES)
        for value in ("0", "-1", "1.5", "two", ""):
            with self.subTest(value=value):
                result = self.run_tests(workers=value)
                self.assertEqual(result.returncode, 2, repr(result))
                self.assertEqual(result.stdout, "")
                self.assertEqual(len(result.stderr.splitlines()), 1, repr(result))
                self.assertIn("JIG_TEST_WORKERS", result.stderr)
                self.assertEqual(list(self.marks.iterdir()), [])


class StopTest(RunTestsCase):
    def test_a_module_past_the_time_limit_fails_the_run_and_leaves_no_process(self):
        # One module hangs, with a child outside its process group and a child that
        # ignores SIGTERM; the other passes. The run fails with the line of the limit,
        # the tests of the other module still count, and all three processes are gone.
        self.module("test_hangs", HANGS, OWN="hangs")
        self.module("test_one", PASSES)
        result = self.run_tests("--limit", str(HANG_LIMIT), "--grace", "1")
        pids = self.pids("hangs")
        self.assertEqual(result.returncode, 1, repr(result))
        self.assertEqual([pid for pid in pids if lives(pid)], [])
        self.assertIn("\nRan 1 tests in ", result.stdout)
        self.assertEqual(self.result_lines(result), [
            f"ERROR: tests.test_hangs: time limit {HANG_LIMIT} s", "FAILED (errors=1)"])

    def test_a_signal_stops_the_modules_and_gives_no_result(self):
        # Two modules hang and a third waits for a worker when the signal comes. The
        # runner exits with 128 plus the signal number and prints no result, no process
        # of the two modules is left, and the third never started.
        self.module("test_a", HANGS, OWN="a")
        self.module("test_b", HANGS, OWN="b")
        self.module("test_c", PASSES)
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(signal=number.name):
                process = subprocess.Popen(
                    self.command("--grace", "1"), env=self.suite_env(2), text=True,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.addCleanup(process.stdout.close)
                self.addCleanup(lambda left=process: left.poll() is None and left.kill())
                pids = self.pids("a", "b")
                process.send_signal(number)
                output, _ = process.communicate(timeout=LIMIT)
                self.assertEqual(process.returncode, 128 + number, repr(output))
                self.assertEqual([pid for pid in pids if lives(pid)], [])
                self.assertEqual(output.splitlines()[1:], [])
                self.assertFalse((self.marks / "ran").exists())
                for name in ("a", "b"):
                    (self.marks / f"{name}.pids").unlink()


if __name__ == "__main__":
    unittest.main()
