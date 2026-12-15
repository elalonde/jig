import http.server
import json
import socket
import threading
import time
import unittest
import urllib.parse

from tests.support import (COMMAND_LIMIT, LIMIT, POLL, ROOT, SHORT_CAP, TempTestCase, run,
                           wait_for)

CI_GREEN = ROOT / "tools" / "ci-green"
TOKEN = "planted-token-value"
SUCCESS = {"name": "build", "conclusion": "success"}
# A run that proves its commit on a line, as the API lists it, once its jobs are green.
LINE_RUN = {"path": ".github/workflows/ci.yml", "event": "push", "head_branch": "0.10",
            "status": "completed"}


def loopback_works():
    """Tell whether a connection to the loopback address gets through.

    The offline build of an unpacked source archive may run with no network at
    all, not even loopback, and these tests talk to a fake API server over it.
    Anywhere else loopback works and the tests run.
    """
    with socket.socket() as server:
        try:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            with socket.create_connection(server.getsockname(), timeout=SHORT_CAP):
                return True
        except OSError:
            return False


# The least time after which a fixture CI changes in a test of the wait: long against
# a wait that ends too early, as one that counts in milliseconds would, and short
# against the wait's limit of LIMIT seconds.
CHANGE_AFTER = 1
# A wait longer than a command of a test may run: a test that gives it passes only
# when the wait ends early, because the command is killed with an error first.
NEVER = 2 * COMMAND_LIMIT


class FakeApi(http.server.ThreadingHTTPServer):
    """Answer the two endpoints the tool reads, one page at a time."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeApiHandler)
        self.runs = []
        self.jobs = {}
        self.status = 200
        self.seen_auth = set()
        self.seen_shas = set()
        # The count of the answers sent, so that a test can change CI only once the
        # tool has read it, however late a busy host lets the tool start.
        self.answers = 0

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


class FakeApiHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        api = self.server
        api.seen_auth.add(self.headers.get("Authorization"))
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        size = int(query["per_page"][0])
        start = (int(query["page"][0]) - 1) * size
        parts = parsed.path.split("/")
        if parsed.path == "/repos/someowner/somerepo/actions/runs":
            api.seen_shas.update(query["head_sha"])
            body = {"workflow_runs": api.runs[start:start + size]}
        elif parts[:5] == ["", "repos", "someowner", "somerepo", "actions"] and parts[-1] == "jobs":
            body = {"jobs": api.jobs[int(parts[6])][start:start + size]}
        else:
            self.send_error(404)
            return
        if api.status != 200:
            self.send_error(api.status)
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        api.answers += 1


@unittest.skipUnless(loopback_works(), "no loopback network for the fake API")
class CiGreenTest(TempTestCase):
    def setUp(self):
        super().setUp()
        self.clone = self.git_init(self.tmp / "clone")
        (self.clone / "file").write_text("content\n")
        self.git_commit_all(self.clone)
        run(["git", "-C", self.clone, "remote", "add", "origin",
             "deploy-alias:someowner/somerepo.git"], env=self.env())
        self.token = self.tmp / "token"
        self.token.write_text(f"{TOKEN}\n")

        self.api = FakeApi()
        thread = threading.Thread(target=self.api.serve_forever, args=(POLL,), daemon=True)
        thread.start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)

    def tool(self, *extra, wait=None):
        options = [] if wait is None else ["--wait", str(wait)]
        return run([CI_GREEN, *options, self.clone, self.token, *extra],
                   env=self.env(JIG_GITHUB_API=self.api.url, JIG_CI_POLL=str(POLL)))

    def after_reads(self, answers, action):
        """Run action once the fake API has sent that many answers and CHANGE_AFTER
        seconds have passed, as CI changes when a job ends. The answers make sure that
        the tool read CI as it was at least once, however late a busy host lets it
        start; the time makes a wait that ends too early end before the change."""
        done = threading.Event()
        start = time.monotonic()

        def changes():
            return self.api.answers >= answers and time.monotonic() - start >= CHANGE_AFTER

        def watch():
            wait_for(lambda: done.is_set() or changes())
            if not done.is_set() and changes():
                action()

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(done.set)

    def later(self, *jobs):
        """Replace the jobs of the one run after the tool's first read of the run and
        its jobs, and no sooner than CHANGE_AFTER, as CI does when a job ends."""
        self.after_reads(2, lambda: self.api.jobs.update({11: list(jobs)}))

    def one_run(self, *jobs):
        self.api.runs = [{"id": 11, "status": "completed"}]
        self.api.jobs = {11: list(jobs)}

    def test_ci_green_exits_0_when_every_job_succeeded(self):
        self.one_run(SUCCESS, dict(SUCCESS, name="other"))
        result = self.tool()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_ci_green_sends_the_token_from_the_file(self):
        self.one_run(SUCCESS)
        self.tool()
        self.assertEqual(self.api.seen_auth, {f"Bearer {TOKEN}"})

    def test_ci_green_asks_about_head_by_default(self):
        self.one_run(SUCCESS)
        self.tool()
        head = run(["git", "-C", self.clone, "rev-parse", "HEAD"], env=self.env()).stdout.strip()
        self.assertEqual(self.api.seen_shas, {head})

    def test_ci_green_exits_1_on_a_failed_job(self):
        self.one_run(SUCCESS, {"name": "bad", "conclusion": "failure"})
        self.assertEqual(self.tool().returncode, 1)

    def test_ci_green_exits_1_on_a_running_job(self):
        self.one_run(SUCCESS, {"name": "running", "conclusion": None})
        self.assertEqual(self.tool().returncode, 1)

    def test_ci_green_exits_1_on_a_skipped_job(self):
        self.one_run({"name": "skipped", "conclusion": "skipped"})
        self.assertEqual(self.tool().returncode, 1)

    def test_ci_green_exits_1_with_no_run(self):
        self.assertEqual(self.tool().returncode, 1)

    def test_ci_green_exits_1_on_a_run_with_no_job(self):
        self.one_run()
        self.assertEqual(self.tool().returncode, 1)

    def test_ci_green_reads_every_run(self):
        self.api.runs = [{"id": 11, "status": "completed"}, {"id": 12, "status": "completed"}]
        self.api.jobs = {11: [SUCCESS], 12: [{"name": "bad", "conclusion": "failure"}]}
        self.assertEqual(self.tool().returncode, 1)

    def test_ci_green_reads_later_pages(self):
        self.one_run(*([SUCCESS] * 100), {"name": "bad", "conclusion": "failure"})
        self.assertEqual(self.tool().returncode, 1)

    def test_ci_green_api_error_is_not_green_and_hides_the_token(self):
        self.one_run(SUCCESS)
        self.api.status = 403
        result = self.tool()
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(TOKEN, result.stdout + result.stderr)

    def test_ci_green_empty_token_file_fails_before_any_request(self):
        self.one_run(SUCCESS)
        self.token.write_text("")
        result = self.tool()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.api.seen_auth, set())

    def test_ci_green_unknown_commit_fails(self):
        self.one_run(SUCCESS)
        self.assertEqual(self.tool("no-such-commit").returncode, 2)

    def test_wait_ends_green_when_a_running_job_succeeds_later(self):
        # The job still runs at the first read and succeeds a second or more later,
        # well inside the time allowed: the wait sees the success and exits 0.
        self.one_run(SUCCESS, {"name": "running", "conclusion": None})
        self.later(SUCCESS, dict(SUCCESS, name="running"))
        result = self.tool(wait=LIMIT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_wait_ends_at_once_on_a_completed_red_job(self):
        # One job has failed while another still runs: nothing can make the commit
        # green, so the tool exits 1 long before its time is up. A run that ends at
        # once takes well under a second, and a busy host adds BUSY_DELAY at a few of
        # its steps; a tool that waited for its limit would take LIMIT seconds.
        self.one_run({"name": "bad", "conclusion": "failure"},
                     {"name": "running", "conclusion": None})
        started = time.monotonic()
        result = self.tool(wait=LIMIT)
        self.assertEqual(result.returncode, 1)
        self.assertLess(time.monotonic() - started, 2 * SHORT_CAP)
        self.assertNotIn("not finished", result.stdout)

    def test_wait_goes_on_while_a_run_is_in_progress_with_only_green_jobs_listed(self):
        # The run is still in progress though its one listed job has succeeded, as when
        # a second job waits for the first and is not listed yet. After the tool has
        # read that, and a second or more later, the job appears, failed, and the run
        # completes: the wait saw it, and exits 1.
        self.api.runs = [{"id": 11, "status": "in_progress"}]
        self.api.jobs = {11: [SUCCESS]}

        def complete():
            self.api.jobs[11] = [SUCCESS, {"name": "later", "conclusion": "failure"}]
            self.api.runs = [{"id": 11, "status": "completed"}]

        self.after_reads(2, complete)
        result = self.tool(wait=LIMIT)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("ci-green: later: failure", result.stdout)

    def test_wait_gives_up_with_ci_not_finished_when_a_job_outlasts_it(self):
        # The job never completes: after the one second allowed, the last line
        # says CI did not finish and the exit is 1.
        self.one_run({"name": "running", "conclusion": None})
        result = self.tool(wait=1)
        self.assertEqual(result.returncode, 1)
        self.assertIn("CI not finished", result.stdout.splitlines()[-1])

    def test_wait_keeps_reading_until_the_first_run_appears(self):
        # CI has not yet made a run for the commit when the wait starts; after the
        # tool's first read, and a second or more later, the run appears and succeeds,
        # so the result is green. A commit with no run has nothing left to run either,
        # so a wait that ended there would fail every release whose run GitHub makes
        # after the first read.
        self.after_reads(1, lambda: self.one_run(SUCCESS))
        result = self.tool(wait=LIMIT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def stuck_line(self, run_id, conclusion, jobs=0):
        return f"ci-green: run {run_id} cannot turn green: conclusion {conclusion}, {jobs} job(s)"

    def test_wait_ends_at_once_on_a_run_that_could_not_start(self):
        # The only run has completed with startup_failure and no job, and never
        # changes. The wait is longer than a command of a test may run, so only a
        # wait that ends early passes: the one line names the run, and there is no
        # second line about the missing jobs.
        self.api.runs = [{"id": 11, "status": "completed", "conclusion": "startup_failure"}]
        self.api.jobs = {11: []}
        result = self.tool(wait=NEVER)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], self.stuck_line(11, "startup_failure"))
        self.assertNotIn("ci-green: no jobs", result.stdout)

    def test_wait_ends_at_once_on_a_cancelled_run_with_no_job(self):
        # A run cancelled before any job started has completed with no job: it can
        # never turn green, so the wait ends at once with the line of that run.
        self.api.runs = [{"id": 11, "status": "completed", "conclusion": "cancelled"}]
        self.api.jobs = {11: []}
        result = self.tool(wait=NEVER)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], self.stuck_line(11, "cancelled"))

    def test_wait_ends_red_on_a_run_that_could_not_start_beside_a_green_run(self):
        # One run is green, the other completed with startup_failure and no job. The
        # commit is not green: the job's line comes first, then the line of the
        # run that could not start, and the exit is 1.
        self.api.runs = [{"id": 11, "status": "completed", "conclusion": "success"},
                         {"id": 12, "status": "completed", "conclusion": "startup_failure"}]
        self.api.jobs = {11: [SUCCESS], 12: []}
        result = self.tool(wait=NEVER)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ["ci-green: build: success", self.stuck_line(12, "startup_failure")])

    def test_wait_goes_on_while_a_queued_run_lists_no_job(self):
        # The run is queued and GitHub lists no job of it yet. After the tool has
        # read that, and a second or more later, the run completes with a green job:
        # the wait held over the queued run, and the result is green.
        self.api.runs = [{"id": 11, "status": "queued"}]
        self.api.jobs = {11: []}

        def complete():
            self.api.jobs[11] = [SUCCESS]
            self.api.runs = [{"id": 11, "status": "completed", "conclusion": "success"}]

        self.after_reads(2, complete)
        result = self.tool(wait=NEVER)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_wait_for_a_run_that_could_not_start_holds_while_another_run_goes_on(self):
        # Run 11 completed with startup_failure and no job; run 12 is in progress
        # with no job listed. The wait goes on until run 12 completes with a green
        # job after the tool's first read, so its job's line is there, and only
        # then ends red with the line of run 11 last.
        self.api.runs = [{"id": 11, "status": "completed", "conclusion": "startup_failure"},
                         {"id": 12, "status": "in_progress"}]
        self.api.jobs = {11: [], 12: []}

        def complete():
            self.api.jobs[12] = [SUCCESS]
            self.api.runs = [self.api.runs[0],
                             {"id": 12, "status": "completed", "conclusion": "success"}]

        self.after_reads(3, complete)
        result = self.tool(wait=NEVER)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ["ci-green: build: success", self.stuck_line(11, "startup_failure")])

    def test_one_read_is_red_on_a_run_that_could_not_start_also_beside_a_green_run(self):
        # Without --wait the same rule holds: a run that completed with
        # startup_failure and no job gives its line last and exit 1, alone and
        # beside a green run. A completed run that the API gives no conclusion
        # is named with "none".
        green = {"id": 11, "status": "completed", "conclusion": "success"}
        failed = {"id": 12, "status": "completed", "conclusion": "startup_failure"}
        cases = {"alone": ([failed], "startup_failure"),
                 "beside a green run": ([green, failed], "startup_failure"),
                 "no conclusion": ([green, {"id": 12, "status": "completed"}], "none")}
        for name, (runs, conclusion) in cases.items():
            with self.subTest(name):
                self.api.runs = runs
                self.api.jobs = {11: [SUCCESS], 12: []}
                result = self.tool()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stdout.splitlines()[-1], self.stuck_line(12, conclusion))

    def test_one_read_of_a_queued_run_with_no_job_says_no_jobs(self):
        # A run that has not completed can still turn green, so it gets no line of
        # its own: with no job listed yet, the last line says there are no jobs.
        self.api.runs = [{"id": 11, "status": "queued"}]
        self.api.jobs = {11: []}
        result = self.tool()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f"ci-green: no jobs for {self.head()}\n")

    def test_wait_without_a_number_of_seconds_is_a_usage_error(self):
        self.assertEqual(run([CI_GREEN, "--wait", "soon", self.clone, self.token],
                             env=self.env()).returncode, 2)

    def head(self):
        return run(["git", "-C", self.clone, "rev-parse", "HEAD"], env=self.env()).stdout.strip()

    def line_runs(self, *runs):
        """Give the fixture API these runs; each is (id, fields that differ from a
        completed push run of ci.yml on the line 0.10, its jobs)."""
        self.api.runs, self.api.jobs = [], {}
        for run_id, fields, jobs in runs:
            self.api.runs.append(dict(LINE_RUN, id=run_id, **fields))
            self.api.jobs[run_id] = list(jobs)

    def line_tool(self, *extra):
        return run([CI_GREEN, "--line", self.clone, self.token, *extra],
                   env=self.env(JIG_GITHUB_API=self.api.url))

    def test_line_names_the_line_of_a_completed_run_of_ci_whose_jobs_all_succeeded(self):
        # A push run of ci.yml on the line 0.10 has completed with two green jobs:
        # the commit already passed CI, so the tool exits 0 and names the run.
        self.line_runs((11, {}, [SUCCESS, dict(SUCCESS, name="other")]))
        result = self.line_tool()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout,
                         f"ci-green: {self.head()} is green on the line 0.10: run 11\n")

    def test_line_names_the_newest_of_two_green_runs(self):
        # The same commit went green on two lines; the later run is the one named.
        self.line_runs((11, {"head_branch": "0.9"}, [SUCCESS]), (12, {}, [SUCCESS]))
        result = self.line_tool()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("on the line 0.10: run 12", result.stdout)

    def assert_no_green_line_run(self, *runs):
        self.line_runs(*runs)
        result = self.line_tool()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f"ci-green: no green run of {self.head()} on a line\n")

    def test_line_does_not_count_a_green_run_on_master(self):
        # The only green run is the one of master, which is what the run of master
        # itself would be: it proves nothing about a line, so the exit is 1.
        self.assert_no_green_line_run((11, {"head_branch": "master"}, [SUCCESS]))

    def test_line_does_not_count_a_run_of_the_line_that_is_still_in_progress(self):
        # Every listed job of the line's run has succeeded, but the run goes on and a
        # later job may still fail, so it is no proof yet and the exit is 1.
        self.assert_no_green_line_run((11, {"status": "in_progress"}, [SUCCESS]))

    def test_line_does_not_count_a_run_of_the_line_with_a_failed_job(self):
        # The line's run completed but one of its jobs failed: exit 1.
        self.assert_no_green_line_run(
            (11, {}, [SUCCESS, {"name": "bad", "conclusion": "failure"}]))

    def test_line_does_not_count_a_green_run_of_another_workflow_file(self):
        # A green run on the line of a workflow other than ci.yml did not run the
        # suite, so it does not stand for it: exit 1.
        self.assert_no_green_line_run((11, {"path": ".github/workflows/other.yml"}, [SUCCESS]))

    def test_line_does_not_count_a_completed_run_of_the_line_with_no_job(self):
        # The line's run completed without running a single job, so it never ran
        # the suite and proves nothing: exit 1.
        self.assert_no_green_line_run((11, {}, []))

    def test_line_does_not_count_a_green_run_of_a_tag(self):
        # A green run whose head branch is the tag v0.10.19 is not a run of a line,
        # though the name holds the digits of one: exit 1.
        self.assert_no_green_line_run((11, {"head_branch": "v0.10.19"}, [SUCCESS]))

    def test_line_does_not_count_a_green_run_of_the_line_that_was_not_a_push(self):
        # A green run on the line 0.10 that a pull request started ran on a merge
        # of other code, not on the pushed commit alone: exit 1.
        self.assert_no_green_line_run((11, {"event": "pull_request"}, [SUCCESS]))

    def test_line_exits_2_when_the_api_does_not_answer(self):
        # Nothing listens on the port the tool is sent to: the answer cannot be
        # read, so the exit is 2 with the error on stderr and no verdict on stdout.
        # The socket keeps its port while the tool runs, because the system could give a
        # free port to the fake server of a test that runs at the same time.
        with socket.socket() as silent:
            silent.bind(("127.0.0.1", 0))
            port = silent.getsockname()[1]
            result = run([CI_GREEN, "--line", self.clone, self.token],
                         env=self.env(JIG_GITHUB_API=f"http://127.0.0.1:{port}"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.startswith("ci-green: "), result.stderr)

    def test_line_with_wait_is_a_usage_error_in_either_order(self):
        # The lookup never waits, so asking it to is refused before any request.
        self.line_runs((11, {}, [SUCCESS]))
        for options in (["--line", "--wait", "5"], ["--wait", "5", "--line"]):
            result = run([CI_GREEN, *options, self.clone, self.token],
                         env=self.env(JIG_GITHUB_API=self.api.url))
            self.assertEqual(result.returncode, 2, options)
        self.assertEqual(self.api.answers, 0)

    def test_line_reads_the_repo_and_commit_of_a_checkout_like_the_runners(self):
        # On the CI runner, the checkout's origin is a plain https address with no
        # .git and no credentials, and the workflow names the commit as a third
        # word. The tool still finds the repo and asks about that commit, not HEAD.
        first = self.head()
        (self.clone / "file").write_text("changed\n")
        self.git_commit_all(self.clone)
        run(["git", "-C", self.clone, "remote", "set-url", "origin",
             "https://github.com/someowner/somerepo"], env=self.env())
        self.line_runs((11, {}, [SUCCESS]))
        result = self.line_tool(first)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.api.seen_shas, {first})


WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
STEP_INDENT = 8

# Stands in for tools/ci-green in a test of the lookup step: it records its words,
# the mode and text of the token file, and exits with the code the test chose.
FIXTURE_CI_GREEN = r'''#!/usr/bin/env python3
import json, os, sys
with open(sys.argv[3]) as handle:
    token = handle.read()
record = {"args": sys.argv[1:], "mode": os.stat(sys.argv[3]).st_mode & 0o777,
          "token": token.strip()}
with open(os.environ["FIXTURE_RECORD"], "w") as handle:
    json.dump(record, handle)
print("fixture lookup line")
sys.exit(int(os.environ["FIXTURE_EXIT"]))
'''


def workflow_steps():
    """Return the steps of the one job of ci.yml, each a dict of its keys.

    A plain value stays a string; a block such as run or env becomes its lines,
    with the indent of the block taken off. This reads only the shape that ci.yml
    uses, so the suite needs no YAML library.
    """
    text = WORKFLOW.read_text()
    steps = []
    key = None
    for line in text.split("    steps:\n", 1)[1].splitlines():
        indent = len(line) - len(line.lstrip())
        if line.lstrip().startswith("#") and indent <= STEP_INDENT:
            continue
        if line.startswith(" " * (STEP_INDENT - 2) + "- "):
            steps.append({})
            line = " " * STEP_INDENT + line[STEP_INDENT:]
            indent = STEP_INDENT
        if indent == STEP_INDENT:
            key, _, value = line.strip().partition(":")
            value = value.strip()
            steps[-1][key] = "" if value in ("", "|") else value
        elif line.strip():
            steps[-1][key] += line[STEP_INDENT + 2:] + "\n"
    return steps


def step_named(steps, name):
    return next(step for step in steps if step.get("name") == name)


def lookup_step(steps):
    return next(step for step in steps if "tools/ci-green --line" in step.get("run", ""))


class WorkflowTest(TempTestCase):
    def test_the_workflow_runs_on_a_push_of_a_branch_and_not_of_a_tag(self):
        # With only branches under push, GitHub starts no run for the tag that
        # publish pushes, which would test the release commit a second time.
        text = WORKFLOW.read_text()
        block = text.split("\non:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(block.split("\n"), ["  push:", "    branches: ['**']"])
        self.assertNotIn("tags", block)

    def test_the_workflow_may_read_both_the_repo_and_the_runs_of_actions(self):
        # Without actions: read the token of the run cannot list the runs of its
        # commit, and the lookup would always fall back to the whole suite.
        text = WORKFLOW.read_text()
        block = text.split("\npermissions:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(sorted(block.split("\n")), ["  actions: read", "  contents: read"])

    def test_the_lookup_runs_only_on_a_push_to_master_after_the_workspace_is_trusted(self):
        # The lookup needs the checkout, and git refuses the workspace until it is
        # trusted, so it comes after both; and it runs on master only, so each push
        # to a line still runs the suite.
        steps = workflow_steps()
        lookup = lookup_step(steps)
        order = [steps.index(step) for step in (
            next(step for step in steps if step.get("uses", "").startswith("actions/checkout")),
            step_named(steps, "Trust the workspace"), lookup, step_named(steps, "make check"))]
        self.assertEqual(order, sorted(order))
        self.assertEqual(lookup["if"],
                         "github.event_name == 'push' && github.ref == 'refs/heads/master'")
        self.assertEqual(lookup["continue-on-error"], "true")

    def test_the_job_check_runs_on_every_push(self):
        # The early end on master skips steps of the job, never the job: a skipped
        # job is not green for ci-green, and would make the release commit red for
        # every later read. So the keys of the job check have no condition.
        text = WORKFLOW.read_text()
        job = text.split("\njobs:\n  check:\n", 1)[1].split("\n    steps:\n", 1)[0]
        keys = [line.strip().partition(":")[0] for line in job.splitlines()
                if line.startswith("    ") and not line.startswith("     ")
                and not line.lstrip().startswith("#")]
        self.assertIn("runs-on", keys)
        self.assertNotIn("if", keys)

    def test_make_check_runs_unless_the_lookup_exited_0(self):
        # The condition of make check reads the result that the lookup writes, by
        # the lookup's own id, and holds for every result but exit 0, also when
        # the lookup did not run and wrote none.
        steps = workflow_steps()
        lookup = lookup_step(steps)
        self.assertIn('echo "result=exit $status" >> "$GITHUB_OUTPUT"', lookup["run"])
        self.assertEqual(step_named(steps, "make check")["if"],
                         f"steps.{lookup['id']}.outputs.result != 'exit 0'")

    def test_the_lookup_keeps_the_exit_of_ci_green_and_ends_with_success_for_each(self):
        # The script of the lookup runs under bash -e, as the runner runs it, with a
        # stand-in for ci-green that exits 0, 1 or 2. Each time the step ends with
        # success, writes that exit as its result, gives ci-green a token file that
        # only its owner can read, removes it after, and never prints the token.
        lookup = lookup_step(workflow_steps())
        work = self.tmp / "work"
        (work / "tools").mkdir(parents=True)
        fixture = work / "tools" / "ci-green"
        fixture.write_text(FIXTURE_CI_GREEN)
        fixture.chmod(0o755)
        (self.tmp / "step.sh").write_text(lookup["run"])
        token_name, token_value = lookup["env"].strip().split(": ", 1)
        self.assertEqual(token_value, "${{ github.token }}")
        for code in (0, 1, 2):
            with self.subTest(exit=code):
                temp = self.tmp / f"runner-temp-{code}"
                temp.mkdir()
                output = self.tmp / f"output-{code}"
                record = self.tmp / f"record-{code}"
                result = run(["bash", "-e", self.tmp / "step.sh"], cwd=work, env=self.env(
                    **{token_name: TOKEN}, RUNNER_TEMP=str(temp), GITHUB_OUTPUT=str(output),
                    GITHUB_SHA="0" * 40, FIXTURE_RECORD=str(record), FIXTURE_EXIT=str(code)))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(output.read_text(), f"result=exit {code}\n")
                seen = json.loads(record.read_text())
                self.assertEqual(seen["args"], ["--line", ".", str(temp / "run-token"), "0" * 40])
                self.assertEqual(seen["mode"], 0o600)
                self.assertEqual(seen["token"], TOKEN)
                self.assertEqual(list(temp.iterdir()), [])
                self.assertNotIn(TOKEN, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
