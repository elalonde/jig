"""jig new: a test project in a temporary root, with doubles for ssh and the other accounts."""

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import unittest

from tests import ssh_support
from tests.support import ROOT, TempTestCase, load_tool, run
from tests.units_support import SSH_DOUBLE

sys.path.insert(0, str(ROOT / "lib"))

import record_ids  # noqa: E402
import jig_ssh  # noqa: E402
import jig_unit_state  # noqa: E402
import comment_lint  # noqa: E402

TOOL = ROOT / "libexec" / "jig-new"
ORCH = "orchtest"
OWNER = "ownerx"
HOST = "bench7"
GITHUB = "ghowner"
PROJECT = "demo"
# The statusLine command that every account gets: jig's own status line.
JIG_STATUS_LINE = "/opt/jig/current/libexec/jig-statusline"
PLACEHOLDER = re.compile(r"@[A-Z_]+@|<[a-z][a-z0-9 ]*>")
PRODUCT_TEMPLATE = ROOT / "templates" / "new" / "product"
PATTERN_TEMPLATE = PRODUCT_TEMPLATE / "tools" / "comment-lint-patterns.txt"
# The names that the files of the comment lint had before they got neutral ones.
OLD_LINT_NAME = re.compile(r"lint-a|lint_a|jig_ids|jig_clones")
# Words that only a reader who knows jig and its process understands. The names in
# the second part count inside a longer word too.
PROCESS_WORD = re.compile(
    r"\b(?:jig|prompt|unit|account|approval|implementer|orchestrator|specwriter|lint\s+A)\b"
    rf"|-dev clone|ws/src|block name|{OLD_LINT_NAME.pattern}", re.IGNORECASE)


def lint_files():
    """Return LINT_FILES of jig new, the files of jig that it copies into a product."""
    return load_tool(TOOL).LINT_FILES


def lines_with(regex, path):
    """List each match of regex in the file at path as path:line: match."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [f"{path}:{number}: {match.group()}" for number, line in enumerate(lines, 1)
            for match in regex.finditer(line)]


def pattern_file_differences(path):
    """List how a lint A pattern file differs from what jig new must write.

    That is the process ID patterns of the shared ID module, in its order, no
    control ID class, no language and no allowance line. An empty list means
    the file is as it should be.
    """
    patterns = comment_lint.read_patterns(path)
    if patterns is None:
        return [f"{path} is missing"]
    differences = []
    written = [pattern.pattern for pattern in patterns.process]
    if written != list(record_ids.PROCESS_ID_PATTERNS):
        differences.append(f"process ID patterns {written} are not those of the module "
                           f"{list(record_ids.PROCESS_ID_PATTERNS)}")
    if patterns.controls:
        differences.append("the control ID part is not empty")
    if patterns.languages:
        differences.append("the language part is not empty")
    if patterns.allow_process_ids:
        differences.append("the file holds the allowance line")
    return differences


# The first line of the block's trust step, which runs to the end of its step 5.
TRUST_STEP_START = "# Claude Code asks whether a folder can be trusted"


class TrustStepMixin:
    """Run the trust step of a written block on the fixture accounts, and read marks."""

    def run_trust_step(self):
        """Run the block's trust step; ssh runs the command in the account's fixture home.

        An account whose fixture home is missing cannot be reached, as ssh to an
        account that does not answer.
        """
        text = (self.srv / "blocks/demo/new.sh").read_text(encoding="utf-8")
        step = text[text.index(TRUST_STEP_START):text.index('echo "step 5 ok"')]
        fake_ssh = ('ssh() {\n  while [ "$1" = -o ]; do shift 2; done\n  local home="$FAKE/accounts/${1%@*}"\n'
                    '  shift\n  [ -d "$home" ] || return 255\n'
                    '  (cd "$home" && HOME="$home" bash -c "$*")\n}\n')
        prelude = (f"set -eu -o pipefail\nSPEC=specwriter\nIMPLS=(implementer)\n"
                    f"d=ws/src/{PROJECT}-dev\nKEX={ssh_support.HYBRID}\n")
        return run(["bash", "-c", prelude + fake_ssh + step], env=self.env(FAKE=str(self.fake)))

    def trust_entry(self, home):
        """Return the entry of the home's -dev clone in its Claude Code state."""
        state = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
        return state["projects"][str(home / "ws" / "src" / f"{PROJECT}-dev")]

    def trust_lines(self, output):
        return [line for line in output.splitlines() if line.startswith("trust ")]


# The account names of the spec's table of accounts and roles, and the placeholders that
# the CLAUDE.md template of jig new holds in their place.
ACCOUNT_PLACEHOLDERS = {"orchestrator": "@ORCH@", "specwriter": "@SPEC@",
                        "implementer": "@IMPL@"}
# A copy of the orchestrator row of that table in the approved spec, for a tree that
# has no approved worktree beside it. The copy leaves out the one clause that the
# template leaves out too, on the steps of another project's move, because that clause
# names a project that has no place in this repo; the comparison removes it anyway.
SPEC_ORCHESTRATOR_ROW = (
    "| Orchestrator | orchestrator | the `-dev` repo, public sources, the jig change log, "
    "its inbox, the screen that `jig wait` prints, which, with the clean room on, is never "
    "a screen of a session in the specwriter account (section 7); at a stall line, read "
    "only, the screen of the other project's orchestrator (`tmux capture-pane` of "
    "`<other>-orch`) and `impl/orch/state.md` in the other project's `-dev` clone "
    "(section 7, \"Waiting on another project\") | prompts, blocks, `impl/orch/`, the "
    "kickoff record, answers in `QUESTIONS.md`, briefs, the spec-phase summary and timing "
    "rows of `specs/00-status.md`, `CLAUDE.md`, `terms.txt`, "
    "`impl/log/<batch ID>-summary.md`, `requests/<ID>.md` in `jig-dev` "
    "| product code, spec text, the reference, a tag |")


def spec_orchestrator_row():
    """Return the orchestrator row of the approved spec, and where it was read.

    The approved worktree sits beside the product clone in a worker account; a tree
    without one, as in CI, uses the copy above.
    """
    spec = ROOT.parent / f"{ROOT.name}-dev-approved" / "specs" / "jig-spec.md"
    try:
        lines = spec.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        if line.startswith("| Orchestrator | "):
            return line, str(spec)
    return SPEC_ORCHESTRATOR_ROW, "the copy in tests/test_jig_new.py"


def as_template_row(row):
    """Return a row of the spec's table in the form that the CLAUDE.md template holds.

    The account names become placeholders. The citations of the spec's parts are left
    out, because lint A refuses a numbered pointer in the product, and so is the clause
    on the steps of another project's move, because it names that project.
    """
    cells = row.split(" | ")
    cells[1] = ACCOUNT_PLACEHOLDERS.get(cells[1], cells[1])
    row = " | ".join(cells)
    row = re.sub(r"\b(orchestrator|specwriter|implementer) account\b",
                 lambda match: ACCOUNT_PLACEHOLDERS[match[1]] + " account", row)
    row = re.sub(r" \(section [0-9]+[^)]*\)", "", row)
    return re.sub(r"; in steps [0-9]+ to [0-9]+ of [^|]*?(?= \|)", "", row)

class JigNewCase(TempTestCase):
    """The fixture layout of jig new: a srv root, an ssh double and fixture accounts."""

    # jig new refuses a line of 75 characters or more in the block it prints, and the
    # block holds the line ORCH_HOME=<home>. A clean-clone build of a release sets
    # TMPDIR to a deep scratch folder, where that line of a fixture home would be too
    # long and the tests would fail for a reason outside jig new, so the fixture lives
    # under /tmp, whose path stays short wherever the tests run.
    TEMP_ROOT = "/tmp"

    def setUp(self):
        super().setUp()
        self.srv = self.tmp / "srv"
        for part in ("blocks", "in", "out"):
            (self.srv / part).mkdir(parents=True)
        self.fake = self.tmp / "fake"
        for account in ("specwriter", "implementer"):
            (self.fake / "accounts" / account).mkdir(parents=True)
        self.bin_dir = self.tmp / "bin"
        self.bin_dir.mkdir()
        self.ssh = self.bin_dir / "ssh-double"
        self.ssh.write_text(SSH_DOUBLE, encoding="utf-8")
        self.ssh.chmod(0o755)
        # The accounts are reached through JIG_SSH; plain ssh and ssh-keygen on PATH
        # are doubles too, so the lists of ssh -Q and the keys come from the fixture.
        self.ssh_fixture = self.tmp / "ssh-fixture"
        ssh_support.install(self.bin_dir, self.ssh_fixture)
        # Only the policy file is a host fact on disk: no status line file and no
        # tool of another kind exists, and jig new must not need one.
        self.policy = self.tmp / "tools" / "policy.toml"
        self.policy.parent.mkdir()
        self.policy.write_text("", encoding="utf-8")
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST, GITHUB_OWNER=GITHUB,
                       MODEL_POLICY=self.policy)

    def host_conf(self, **values):
        text = "# host facts\n" + "".join(f"{key}={value}\n" for key, value in values.items())
        (self.srv / "host.conf").write_text(text, encoding="utf-8")

    def new(self, *args, **extra):
        env = self.env(PATH=f"{self.bin_dir}:{os.environ['PATH']}", JIG_SSH=str(self.ssh),
                       FAKE=str(self.fake), JIG_SRV=str(self.srv), USER=ORCH, LOGNAME=ORCH)
        env.update(extra)
        return run([TOOL, *args], env=env)

    def account(self, name):
        return self.fake / "accounts" / name

    def snapshot(self):
        """Every path under the temporary root, with its mode, time and content."""
        found = {}
        for top, dirs, files in os.walk(self.tmp):
            for name in dirs + files:
                path = os.path.join(top, name)
                # The logs of the doubles, and the time of the folder that gets them,
                # change with each call, outside what jig new makes.
                if name in ("ssh-targets", "ssh-calls", "ssh-keygen-calls", "ssh-fixture"):
                    continue
                info = os.lstat(path)
                content = b""
                if stat.S_ISREG(info.st_mode):
                    with open(path, "rb") as stream:
                        content = stream.read()
                found[path] = (info.st_mode, info.st_mtime_ns, content)
        return found

    def made(self):
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result


class JigNewTest(JigNewCase):

    def test_new_project_makes_every_path(self):
        self.made()
        orch, spec, impl = self.home, self.account("specwriter"), self.account("implementer")
        for home in (orch, spec, impl):
            for path in ("ws/src", "ws/prompts/demo", "ws/reviews/demo", ".config/jig/demo.conf",
                         ".ssh/demo_dev_deploy", ".ssh/demo_dev_deploy.pub"):
                self.assertTrue((home / path).exists(), f"{home}/{path}")
            conf = (home / ".config/jig/demo.conf").read_text(encoding="utf-8")
            self.assertIn("REPO=~/ws/src/demo-dev\n", conf)
            self.assertIn("BRANCH=0.1\n", conf)
            self.assertIn(f"ORCH_ACCOUNT={ORCH}\n", conf)
            values = [line for line in conf.splitlines() if not line.startswith("#")]
            self.assertNotIn("<", "\n".join(values))
            config = (home / ".ssh/config").read_text(encoding="utf-8")
            self.assertIn("Host github-demo-dev\n", config)
        for home in (orch, impl):
            self.assertTrue((home / ".ssh/demo_deploy").exists())
            self.assertIn("Host github-demo\n", (home / ".ssh/config").read_text("utf-8"))
        self.assertFalse((spec / ".ssh/demo_deploy").exists())
        for path in (spec / "ws/ref", spec / "ws/ref/demo"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        self.assertFalse((orch / "ws/ref").exists())
        for part in ("blocks", "in", "out"):
            path = self.srv / part / "demo"
            self.assertTrue(path.is_dir())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o2775)
        self.assertTrue((self.srv / "blocks/demo/new.sh").is_file())

        # The two clones are siblings: the product clone is beside the -dev clone and
        # not inside it.
        dev = orch / "ws/src/demo-dev"
        product = orch / "ws/src/demo"
        self.assertFalse((dev / "demo").exists())
        for name in ("demo-dev/CLAUDE.md", "demo-dev/impl/orch/ORCHESTRATOR.md",
                     "demo-dev/impl/orch/state.md", "demo-dev/impl/orch/handoff.md",
                     "demo-dev/checks.tsv", "demo-dev/Makefile", "demo-dev/.gitignore",
                     "demo-dev/terms.txt",
                     "demo/Makefile", "demo/tools/comment-lint.sh", "demo/lib/comment_lint.py",
                     "demo/lib/record_ids.py", "demo/lib/sibling_clones.py", "demo/hooks/commit-msg",
                     "demo/.gitignore", "demo/tools/comment-lint-patterns.txt",
                     "demo/.github/workflows/ci.yml"):
            path = orch / "ws/src" / name
            self.assertTrue(path.is_file(), name)
            self.assertIsNone(re.search(r"@[A-Z_]+@", path.read_text(encoding="utf-8")), name)
        self.assertTrue(os.access(product / "hooks/commit-msg", os.X_OK))
        self.assertEqual(pattern_file_differences(product / "tools/comment-lint-patterns.txt"), [])
        terms = (dev / "terms.txt").read_text(encoding="utf-8").split()
        for term in (OWNER, HOST, GITHUB):
            self.assertIn(term, terms)
        orchestrator = (dev / "impl/orch/ORCHESTRATOR.md").read_text(encoding="utf-8")
        self.assertIn(f"# as {OWNER} on {HOST}", orchestrator)
        self.assertIn("jig wait demo <ID>", orchestrator)
        self.assertIn("state file", orchestrator)
        self.assertIn("prefs.md", orchestrator)
        self.assertNotIn("demo", (dev / ".gitignore").read_text(encoding="utf-8"))
        for repo, origin in ((dev, f"github-demo-dev:{GITHUB}/demo-dev.git"),
                             (product, f"github-demo:{GITHUB}/demo.git")):
            log = run(["git", "-C", repo, "log", "--format=%B", "0.1"], env=self.env())
            self.assertEqual(log.returncode, 0, log.stderr)
            self.assertIn("Co-Authored-By: Claude", log.stdout)
            url = run(["git", "-C", repo, "remote", "get-url", "origin"], env=self.env())
            self.assertEqual(url.stdout.strip(), origin)
            status = run(["git", "-C", repo, "status", "--porcelain"], env=self.env())
            self.assertEqual(status.stdout, "")
            # jig start wants the branch of BRANCH checked out.
            branch = run(["git", "-C", repo, "branch", "--show-current"], env=self.env())
            self.assertEqual(branch.stdout, "0.1\n")

    def test_standing_prompt_names_the_clean_room_rules(self):
        # The orchestrator's standing prompt must carry the clean-room rules itself: a
        # session started outside the -dev repo does not load CLAUDE.md, and would then
        # have no rule that keeps it out of the reference.
        self.made()
        path = self.home / "ws/src/demo-dev/impl/orch/ORCHESTRATOR.md"
        orchestrator = " ".join(path.read_text(encoding="utf-8").split())
        self.assertIn("never read `~/ws/ref`", orchestrator)
        self.assertIn("ssh keys into the worker accounts only through jig", orchestrator)
        self.assertIn("no path under `~/ws/ref`", orchestrator)
        self.assertIn("never copy reference-derived text into a prompt", orchestrator)

    def made_text(self, name):
        """Make a project and return one of its files with every run of blanks as one space."""
        self.made()
        return " ".join((self.home / "ws/src/demo-dev" / name).read_text(encoding="utf-8").split())

    def test_made_claude_md_states_the_path_rule_of_the_sibling_clones(self):
        # The common part says where the two clones are, that a path starts at the repo
        # name, and that a command in the -dev clone names the product as ../demo/.
        text = self.made_text("CLAUDE.md")
        self.assertIn("The product clone is its sibling, `~/ws/src/demo`; no clone is "
                      "inside another.", text)
        self.assertIn("starts at the repo name", text)
        self.assertIn("`demo-dev/specs/...` is a file of the -dev clone, and `demo/...` is "
                      "a file of the product clone.", text)
        self.assertIn("names the product clone as `../demo/`, for example "
                      "`make -C ../demo check`.", text)
        common = text[:text.index("## Project part")]
        self.assertNotIn("demo-dev/demo", common)

    def test_made_check_rows_reach_the_product_clone_beside_the_dev_clone(self):
        # The make-check row runs in the root of the -dev clone, as jig run-check runs
        # it, and reaches the product's make check through ../demo.
        self.made()
        dev = self.home / "ws/src/demo-dev"
        rows = (dev / "checks.tsv").read_text(encoding="utf-8").splitlines()
        command = next(row.split("\t")[1] for row in rows if row.startswith("make-check\t"))
        self.assertEqual(command, "make -C ../demo check")
        result = run(["sh", "-c", command], env=self.env(), cwd=dev)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("comment-lint: clean", result.stdout)

    def test_made_claude_md_ties_the_clean_room_rules_to_the_profile(self):
        # The tools read the clean room from the project profile, and the default is off,
        # so a new project's rules must say which ones hold only with the clean room on.
        # Every task loads CLAUDE.md, so it keeps only the rules that a worker needs, under
        # their old numbers because records cite them by number; the orchestrator's rules 1
        # and 3, and the sentences on the split of the roles, are not in it.
        text = self.made_text("CLAUDE.md")
        for line in ("public docs only when the clean room is off",
                     "The project profile in the kickoff record has the switch `clean room` "
                     "(`on` or `off`). Rule 2 applies when it is `on`. Rules 4 and 5 apply in "
                     "every project. Rules 1 and 3 are for the orchestrator, in "
                     "`impl/orch/ORCHESTRATOR.md`.",
                     "2. A finding cites the reference by `file:line` and never quotes it. "
                     "4. The implementer reads a spec document at its approved tag, which the "
                     "prompt names, in `~/ws/src/demo-dev-approved/`. 5. Excluded sources "
                     "named in the kickoff record stay excluded after the reference is "
                     "archived; `terms.txt` and lint A carry them."):
            self.assertIn(line, text)
        for old in ("1. The orchestrator never reads",
                    "3. A prompt names no path under",
                    'The kickoff record has a section "Project profile"',
                    "the second part of rule 1",
                    "The permission wall is",
                    "When jig can read no value for `clean room`",
                    "a project never moves the spec writer into the implementer account",
                    "The same split applies to every project",
                    "when the project has no reference"):
            self.assertNotIn(old, text)
        # The orchestrator keeps the rule on no value for the clean room once, in its
        # standing prompt, where it was before.
        standing = self.made_text("impl/orch/ORCHESTRATOR.md")
        self.assertEqual(standing.count("can read no value for `clean room`"), 1)

    def test_made_claude_md_holds_the_security_defect_rule_and_the_standing_prompt_rule_1(self):
        # A new project gets the rule on a known security defect of the reference as a
        # section of its own, which says that it holds only with a reference, so jig new
        # need not know the profile yet. The first clean-room rule is the orchestrator's,
        # so only its standing prompt holds it, once, and it names every jig command that
        # reaches the worker accounts, jig upgrade and jig branch too.
        text = self.made_text("CLAUDE.md")
        section = text.split("## A known security defect of the reference", 1)[1]
        section = section.split(" ## ", 1)[0]
        for rule in ("This section holds in a project with `reference` yes in the project "
                     "profile.",
                     "is named only by its open-item ID, `OI-n`, in `CLAUDE.md` and in every "
                     "record. No record says more about the defect than that ID.",
                     "Work on such a defect is defensive only: the project's own rule, "
                     "written as an approved difference from the reference, with a test.",
                     "No unit writes a tool that is aimed at systems outside the project.",
                     "The disclosure of such a defect is Eric's decision.",
                     "the session does not send the same request again in other words. It "
                     "makes the scope of the work smaller, and then the orchestrator writes "
                     "a brief to Eric.",
                     "A record of such a defect is never deleted."):
            self.assertIn(rule, section)
        self.assertNotIn("uses its ssh keys", text)
        standing = self.made_text("impl/orch/ORCHESTRATOR.md")
        rule_1 = ("use your ssh keys into the worker accounts only through jig (`jig start`, "
                  "`jig wait`, `jig send`, `jig close`, `jig cat`, `jig upgrade`, "
                  "`jig branch`). With the clean room on: never read `~/ws/ref`;")
        self.assertEqual(standing.count(rule_1), 1)
        self.assertEqual(standing.count("never copy reference-derived text into a prompt"), 1)

    def test_standing_prompt_gives_the_watcher_of_several_units_and_its_restart(self):
        # The watcher takes several unit IDs, each with optional minutes, and ends with
        # the whole output of a wait. The standing prompt must say so, say how to give
        # it new arguments, and say why minutes go into one start only: a restart with
        # the minutes of a unit that has ended makes the watcher exit at once. It must
        # also say that jig wait ends at a unit that stopped with no report, with or
        # without a commit that is not pushed, that the orchestrator then reads the report
        # or the progress file and escalates, and that no end comes from a screen with no
        # change.
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        for rule in ("`jig orch demo events --next [<unit ID>[:<minutes>] ...]`",
                     "While units run, pass the ID of each running unit as a `<unit ID>`: "
                     "the watcher then also runs `jig wait` on each of them.",
                     "the watcher prints the whole output of that wait, then the line "
                     "`jig wait <unit ID> exit <code>: <last line>`, and ends.",
                     "each other end gives the whole output of the wait, then the line "
                     "`jig wait <ID> exit <code>: <last line>`.",
                     "To give the watcher a new unit ID or new minutes while it runs, end "
                     "the running watcher and start it again with the new arguments.",
                     "Give the minutes of a unit in one start of the watcher only, not in "
                     "each restart after it: `jig wait` refuses `--expected` for a unit "
                     "with no lock, also when the report of that unit is on origin, so a "
                     "watcher that starts again with `<unit ID>:<minutes>` after the end of "
                     "that unit exits at once with that refusal.",
                     "- A unit that stopped with no report and a commit that is not pushed "
                     "(exit 8): first read its report with "
                     "`jig cat demo <account> <ID>-report.md`.",
                     "- A unit that stopped with no report (exit 9): first read its progress "
                     "file with `jig cat demo <account> <ID>-progress.md`,",
                     "- A fault of the state file (exit 10)",
                     "Do not start `jig wait` on a unit again after an end with no report "
                     "(exit 8 or 9): that unit no longer runs.",
                     "After a dialog that Eric answered, or when a unit gets a new expected "
                     "time after the timeout, the unit works on: pass its unit ID to your "
                     "watcher again,"):
            self.assertIn(rule, text)
        waiting = text.split("## Waiting on a session")[1].split("## Waiting on another")[0]
        self.assertNotIn("no change", waiting)
        # A wait is forbidden again only at a unit that stopped; after an answered dialog
        # or a timeout the unit still runs and must be watched again.
        self.assertNotIn("again after any of these ends", waiting)
        # The form of the older watcher, one unit ID and one line at the end of a wait,
        # is gone.
        self.assertNotIn("--next [<unit ID>]`", text)
        self.assertNotIn("one line `jig wait", text)
        self.assertNotIn("each other end gives the line", text)

    def test_made_claude_md_has_the_context_limits_and_the_run_of_jig_ctx_after_each_step(self):
        # A unit of a new project learns its limits, 400k and 430k, what each exit code of
        # jig ctx asks of it, that the report is still written at a limit, and what OK and
        # STOPPED mean, each rule said once in two bullets; the old limits of 200k and
        # 230k, and of 250k and 280k before them, and the longer bullets that said the
        # limits twice, are gone.
        text = self.made_text("CLAUDE.md")
        for rule in ("- After each step, run `jig ctx`. At exit 0 or 2, go on. At exit 3 "
                     "(about 400k tokens of context), start no new step. At exit 4 (about "
                     "430k), stop after the last complete pushed commit, with a clean tree. "
                     "At exit 3 or 4, still write, commit and push the report: the report is "
                     "no new step.",
                     "- `OK` in a report means that every step of the prompt is done. A unit "
                     "that stops with steps left reports `STOPPED: <reason>` and names the "
                     "first step that is not done, never `OK: partial`: `jig batch` starts "
                     "the units that depend on an `OK` unit, and starts a `STOPPED` unit "
                     "again."):
            self.assertEqual(text.count(rule), 1, rule)
        for old in ("Start no new step above about 200k",
                    "At exit 3 (200k)",
                    "At exit 2, no size",
                    "the limits above still hold",
                    "the unit still writes, commits and pushes its report",
                    "takes any `OK` for done",
                    "200k", "230k", "250k", "280k"):
            self.assertNotIn(old, text)

    def test_made_orchestrator_md_gives_no_old_context_limit(self):
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        self.assertNotIn("250k", text)
        self.assertNotIn("280k", text)

    def test_made_claude_md_has_the_vector_rules_the_checks_and_every_tool(self):
        # An implementer must learn the vector rule before jig report refuses its report,
        # and every session must know how a check is run and which tools a unit runs.
        # The parts that only the orchestrator needs, the columns of checks.tsv, the
        # command of the recompute row, the phase gate and the commands of the
        # orchestrator and of Eric, are in its standing prompt and not in CLAUDE.md.
        text = self.made_text("CLAUDE.md")
        for line in ("| the reference, an edit in the product's vector directory |",
                     "in the product, the product's vector directory and no other file, with "
                     "the ledger entry of each such product commit",
                     "`-dev`, the product's vector directory, public sources",
                     "## Checks `checks.tsv` names every check. A unit runs every check its "
                     "prompt names through `jig run-check demo <name>`. The command runs the "
                     "check within its time cap; a heavy check first waits for a free slot "
                     "of the host. It writes the exit code to "
                     "`~/ws/reviews/demo/<ID>-<name>.exit`. The unit writes `checks: none` "
                     "and `context: none` in its report, and never a measured value: "
                     "`jig report` fills both. ",
                     " The next paragraph and the section \"Recompute list\" are for a "
                     "project with a vector set. A project without one leaves out this "
                     "sentence and both. A project with a vector set has the row "
                     "`recompute`, in the specwriter account. Only the spec writer writes "
                     "the product's vector directory, in a product commit that changes no "
                     "other product file. A unit whose commits change a vector, a recompute "
                     "script or an input of a script copies the vectors it changed, then "
                     "runs the row `recompute` after its last such commit. The row must exit "
                     "0. ## Recompute list "):
            self.assertIn(line, text)
        for old in ("reports their exit codes",
                    "the command `jig recompute",
                    "The phase gate runs every row except",
                    "HEAVY_SLOTS",
                    "time cap in seconds",
                    "`BRANCH`",
                    "The unit writes the placeholders"):
            self.assertNotIn(old, text)
        tools = text.split("## Tool list", 1)[1].split("## Project part", 1)[0]
        self.assertEqual(tools.strip(), " ".join(
            "- `make check` in the product: dependencies, hook install, tests, lint A "
            "(`tools/comment-lint.sh`). "
            "- `make check` in `-dev`: the sidecar tests, which run `jig trace check`. "
            "- jig, run by a unit: `jig ctx` after each step, `jig run-check` for each "
            "check its prompt names, `jig validate report` on its report, and "
            "`jig trace gen` and `jig trace form` for the trace entries and the ledger "
            "entry of its commits. "
            "- `jig recompute` and `jig trace coverage` are the commands of the rows "
            "`recompute` and `coverage`, run only through `jig run-check` in the "
            "specwriter account. The spec unit that writes the first `specs/ids.tsv` "
            "adds the row `coverage`.".split()))
        standing = self.made_text("impl/orch/ORCHESTRATOR.md")
        for line in ("`checks.tsv` has the columns name, command, account and time cap in "
                     "seconds. An optional fifth column gives the weight, `heavy` or "
                     "`light` (light when it is missing); when the host config sets "
                     "`HEAVY_SLOTS`, a heavy row waits for a free heavy slot of the host, "
                     "and the wait does not count toward its time cap.",
                     "The row `recompute` has the command `jig recompute demo <product "
                     "vector directory>`. The product vector directory is the directory of "
                     "the product where CI reads the vectors, as a path from the root of "
                     "the product clone. The phase gate runs every row except `recompute`. "
                     "Before you start the unit that makes the first vector set, add to "
                     "`CLAUDE.md`, from jig's `CLAUDE.md` template, the sentence before "
                     "paragraph 2 of \"Checks\", paragraph 2 and the section \"Recompute "
                     "list\".",
                     "`BRANCH` in `~/.config/jig/demo.conf` names the line that units start "
                     "from, and it changes only between batches. A patch goes on the "
                     "current line; a minor or major on a new line.",
                     "A reviewer runs at the model one family above the writer. The spec "
                     "review runs as specwriter; the phase-close code review runs as "
                     "implementer."):
            self.assertEqual(standing.count(line), 1, line)
        commands = standing.split("- The jig commands that you run: ", 1)[1]
        commands = commands.split(" ## ", 1)[0]
        for tool in ("start", "batch", "status", "wait", "cat", "send", "report", "close",
                     "hold", "unhold", "orch", "ctx", "validate prompt | report", "which"):
            self.assertIn(f"`jig {tool}`", commands)
        self.assertIn("Eric runs `jig run`, as the owner, with the line that you print, and "
                      "`jig tag`, in the tag block.", commands)

    def test_standing_prompt_has_the_profile_and_the_batch_rules(self):
        # A new orchestrator learns from its standing prompt alone how a batch runs, what
        # each stop means, and that a worker must be closed before its account is free.
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        self.assertIn("## Running a batch", text)
        for line in ("one line `<switch>: <value>` for each of the six switches: `reference`, "
                     "`clean room`, `oracle`, `differences review`, `pre-check` and "
                     "`review after a risky unit`.",
                     "With the clean room on, a session in the specwriter account: `jig wait` "
                     "prints no screen",
                     "or, with the clean room on, a session in the specwriter account with no "
                     "screen change at a second wait;",
                     "`jig batch demo <batch file>` runs a batch.",
                     "with 5 columns, the kind: `unit`, `pre-check` or `review`.",
                     "Outside a batch, close a finished worker 1 minute after its report "
                     "with `jig close demo <ID>`",
                     "next start in the same account, and otherwise 1 minute after the "
                     "report.",
                     "`jig close demo <ID> --dead`",
                     "`jig hold demo` writes `/run/jig/hold/demo`",
                     "`jig unhold demo` removes it",
                     "a must-fix or should-fix finding of a `pre-check` row.",
                     "a must-fix finding of a `review` row",
                     "The batch does not close that worker, so its lock stays, and `jig start` "
                     "refuses a rerun until you run `jig close`.",
                     "exits only when every worker that reported is closed, which can be up to "
                     "1 minute later.",
                     "`NEEDS SPEC` does not stop the batch",
                     "`STOPPED` does not stop the batch either",
                     "`batch: <batch file> restart: <ID> reported STOPPED; start <k> of 3`",
                     "`batch: <batch file> not OK: <ID> reported STOPPED 3 times; its "
                     "dependents are blocked`"):
            self.assertIn(line, text)
        self.assertNotIn("phase 1", text)

    def test_standing_prompt_starts_the_event_watcher_first(self):
        # The supervisor types nothing into the session, so an orchestrator that never
        # starts its watcher would miss every event. The first rule of the session rules
        # names the watcher that ends at the first event, how the harness runs it (one
        # turn when it ends, no deadline, not the tool that gives a turn for each line),
        # its start again after each wake, the unit ID in place of a separate jig wait,
        # and the once-read of the old session's events; a fresh session reads those
        # events too, and no line says that the supervisor sends a line into the session.
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        rules = text.split("## Session rules", 1)[1]
        first = rules.split(" - ", 2)[1]
        for part in ("The first thing after each start of this session: start one "
                     "background watcher, `jig orch demo events --next "
                     "[<unit ID>[:<minutes>] ...]`, as a background command of the harness "
                     "that gives you one turn when the command ends (in Claude Code, a Bash "
                     "command run in the background).",
                     "Set no deadline on it,",
                     "(in Claude Code, not with the Monitor tool).",
                     "After each wake, act on what it printed, then start it again.",
                     "While units run, pass the ID of each running unit as a `<unit ID>`:",
                     "Run no separate `jig wait` in the background.",
                     "Never run two watchers at once,",
                     "`~/ws/reviews/demo/orch/events.log`",
                     "`~/ws/reviews/demo/orch/events.mark`",
                     "the lines between the last two start lines: `jig orch demo events --old`.",
                     "Act on each of these events that `state.md` and `handoff.md` do not "
                     "show as handled"):
            self.assertIn(part, first)
        self.assertIn("the events of the old session (`jig orch demo events --old`)", rules)
        self.assertNotIn("into this session",
                         text.replace("types only the wake line into this session", ""))
        self.assertNotIn("supervisor sends", text)
        self.assertNotIn("announces", text)
        self.assertNotIn("Start no second one", text)
        # Minutes occur in the first rule only as the expected duration that the
        # watcher passes on to a wait, never as a time limit on the watcher itself.
        rest = first
        for allowed in ("[:<minutes>]", "<unit ID>:<minutes>", "new minutes",
                        "the minutes of a unit"):
            rest = rest.replace(allowed, "")
        self.assertNotIn("minutes", rest)
        # The tool that gives a turn for each line is named only to rule it out, never
        # as the way to run the watcher.
        self.assertEqual(text.count("Monitor"), 1)
        self.assertNotIn("(in Claude Code, the Monitor tool)", text)
        self.assertNotIn("deadline that the tool allows", text)
        # A batch and a fresh session pass the unit ID to the watcher instead of a
        # jig wait of their own.
        self.assertIn("In a batch, pass the ID of each running row to the watcher, which "
                      "runs `jig wait` on each;", text)
        self.assertIn("passes the ID of each running unit to its watcher", text)
        self.assertNotIn("run `jig wait` on the running unit", text)
        self.assertNotIn("runs `jig wait` on the running unit", text)

    def test_standing_prompt_holds_one_review_a_fix_unit_and_the_backlog(self):
        # The spec loop has one Fable review of a spec document or a plan and at most
        # one fix unit after it; the findings that are not must-fix go to the backlog.
        # The rule of review rounds is gone, so an orchestrator does not order a second
        # review after the fix.
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        loop = text[text.index("- Spec loop:"):text.index("- Batches:")]
        for rule in ("A spec document or a plan gets at most one Fable review, and only "
                     "where jig's spec says that one is needed",
                     "one fix unit applies every must-fix finding, and no second review "
                     "follows the fix unit.",
                     "Every finding that is not must-fix goes to the backlog: add a line for "
                     "it to `impl/orch/backlog.md`.",
                     "A line leaves the backlog when a unit or a spec revision takes it.",
                     "when a fix unit ran, the row of each of these documents has four "
                     "cells, with the same review ID and fix ID, also when the fix unit did "
                     "not change that document."):
            self.assertIn(rule, loop)
        # Only the rule of a refused push counts rounds, those of fetch and rebase.
        push = ("up to 3 rounds while git reports no conflict. A conflict in a rebase, or a "
                "refused push in the third round,")
        self.assertIn(push, text)
        self.assertIsNone(re.search(r"\brounds?\b", text.replace(push, "")))
        self.assertIn("`backlog.md` (the findings of a spec or plan review that are not "
                      "must-fix,", text)

    def test_standing_prompt_celebrates_every_release_by_its_size(self):
        # An orchestrator learns from the standing prompt alone that a release, a patch
        # too, gets its own celebration. The made prompt must say this in the part on
        # updates and celebrations, with the line limit and the content for a patch, a
        # minor and a major release.
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        part = text.split("Updates and celebrations:", 1)[1].split("## Blocks", 1)[0]
        for line in ("every release of every project, a patch too, gets a text celebration "
                     "in the console and in `updates.log`.",
                     "A bigger version change gets a bigger celebration.",
                     "A patch release gets at most 5 lines: what it fixes.",
                     "A minor release gets at most 12 lines: what it adds, with the numbers.",
                     "A major release gets the longest, at most 30 lines, with the story of "
                     "the version."):
            self.assertIn(line, part)

    def test_standing_prompt_lists_the_events_without_an_hourly_update_line(self):
        # The supervisor appends no "hourly update" event, so the standing prompt lists
        # the events it does append and names no such line, which the orchestrator would
        # otherwise wait for.
        text = " ".join(self.made_text("impl/orch/ORCHESTRATOR.md").split())
        self.assertIn("(the `inbox:` and `readback:` lines, the lines `report: <ID> <status>` "
                      "and the reminders)", text)
        self.assertNotIn("`hourly update`", text)

    def test_standing_prompt_closes_a_reporting_worker_after_one_minute(self):
        # A worker that reported is closed 1 minute after its report, in a batch and
        # outside one, so no sentence about a close names 10 minutes.
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        for sentence in re.split(r"(?<=[.:]) ", text):
            if "10 minutes" in sentence:
                self.assertNotIn("close", sentence)
        self.assertEqual(len(re.findall(r"\b1 minute (after|later)", text)), 3, text)

    def test_standing_prompt_tells_eric_of_a_loop_that_is_down_or_stopped(self):
        # A project whose loop died runs with no supervisor, so the rule to tell Eric at
        # once stands in the common part, before the project part.
        common = self.made_text("impl/orch/ORCHESTRATOR.md").split("## Project part")[0]
        self.assertIn("At a line `loop-down: ...` and at a line `loop: stopped: ...`, tell "
                      "Eric at once, in one plain line, with what the line says.", common)

    def test_standing_prompt_holds_the_end_of_a_turn_and_the_form_of_the_waiting_file(self):
        # An orchestrator that ends its turn with no unit running and no declared wait
        # sits idle in silence; the standing prompt names the three states that may end
        # a turn, the waiting file and its form, and what to do at an idle event and at
        # each line of jig batch.
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        for line in ("Before you end a turn, check that one of these holds: - a unit or a "
                     "batch runs, and the watcher runs with the ID of each running unit, "
                     "except a row that a batch started while the watcher held report "
                     "lines; - "
                     "you wait on purpose, because no work is ready, or the next step waits "
                     "on Eric or on another project; you told Eric so once, in one plain "
                     "line; and you wrote the waiting file for this wait; - you ran "
                     "`jig orch demo rollover`. When none holds, do the next step.",
                     "The waiting file is `~/ws/reviews/demo/orch/waiting`: one line, the "
                     "output of `date -Iseconds`, one space, and the reason of the wait in "
                     "plain words,",
                     "When a wait follows a unit, write the file after the worker of that "
                     "unit is closed.",
                     "`idle: no unit since <HH:MM>; start the next step, or write why you "
                     "wait in ~/ws/reviews/demo/orch/waiting`.",
                     "- An idle event: do the next step, or write the waiting file and tell "
                     "Eric once.",
                     "- A line `batch: <batch file> refused: <reason>`: fix the batch file "
                     "and start the batch again, or tell Eric.",
                     "- A line `batch: <batch file> ended: <exit code>`: read the tail of the "
                     "output file of the batch. When you still wait, write the waiting file "
                     "again,"):
            self.assertIn(line, text)

    def test_templates_give_the_refused_push_in_three_rounds_and_no_single_rebase(self):
        # The push of a report can lose a race with origin more than once, so every
        # template gives up to 3 rounds of fetch, rebase and push, and a unit that still
        # cannot push leaves its report where the orchestrator can read it.
        rounds = ("push again, up to 3 rounds while git reports no conflict. A conflict in "
                  "a rebase, or a refused push in the third round, is an escalation.")
        claude = self.made_text("CLAUDE.md")
        standing = self.made_text("impl/orch/ORCHESTRATOR.md")
        self.assertIn("A push to `-dev` that is refused: fetch, rebase the unpushed commits, "
                      "and " + rounds, claude)
        self.assertIn("A unit that cannot push its report commit also writes its report to "
                      "`~/ws/reviews/demo/<ID>-report.md`, and stops with the text of its "
                      "report as its last message", claude)
        self.assertIn("A push to `-dev` that is refused: fetch, rebase your unpushed commits, "
                      "and " + rounds, standing)
        for text in (claude, standing):
            self.assertNotIn("rebase the unpushed commits once", text)
            self.assertNotIn("a second refusal", text)

    def test_standing_prompt_moves_the_line_with_jig_branch_after_a_minor_or_major(self):
        # After a minor or major release the orchestrator runs jig branch before its next
        # batch, with its own changes pushed first, who pushes the new line in each
        # repository, no batch after an exit 1 and a word to Eric, and the owner block
        # for an older jig.
        text = " ".join(self.made_text("impl/orch/ORCHESTRATOR.md").split())
        for rule in ("After the release of a minor or major, move the project to the line "
                     "of the next minor or major before your next batch.",
                     "No block makes a new line. The unit that pushes the new line pushes "
                     "its branch in the product at the head of the current line, and runs "
                     "on the current line; you push the branch in `-dev` at the head of the "
                     "current line. The work on the new line starts in a later batch, after "
                     "`jig branch`.",
                     "commit and push your own changes, the idle lines of `updates.log` "
                     "among them, so that your `-dev` clone is clean, and run "
                     "`jig branch demo <line>`.",
                     "When it exits 1, start no batch on the line, and tell Eric which clone "
                     "or conf file failed and why.",
                     "With a jig older than 0.10.0, which has no `jig branch`, each move of "
                     "`BRANCH` stays an owner block that Eric runs."):
            self.assertIn(rule, text)

    def test_orchestrator_templates_hold_no_hourly_update(self):
        # Nothing starts an update each hour any more, so neither the standing prompt
        # nor the handoff template may give the orchestrator a rule for one; the
        # standing prompt says instead when an update is written.
        self.made()
        texts = {}
        for name in ("ORCHESTRATOR.md", "handoff.md"):
            path = self.home / "ws/src/demo-dev/impl/orch" / name
            texts[name] = " ".join(path.read_text(encoding="utf-8").split())
            self.assertNotIn("hourly update", texts[name].lower(), name)
        self.assertIn("- Update: write one as the first message to the console in each "
                      "session, and when a result changes what Eric expects or something "
                      "needs him; never by the clock.", texts["ORCHESTRATOR.md"])

    def test_standing_prompt_shows_each_celebration_at_eric_next_message(self):
        # A celebration shown before Eric writes can scroll past unseen. The common part
        # of the standing prompt, apart from the preferences included above it, holds
        # the rule of when to show one, the item in state.md that keeps it until then,
        # and the order at the top of a reply.
        text = " ".join(self.made_text("impl/orch/ORCHESTRATOR.md").split())
        part = text.split("Updates and celebrations:", 1)[1].split("## Blocks", 1)[0]
        for line in ("write each celebration to `updates.log` when it happens. Show it in "
                     "the console at the top of your reply to Eric's next message, and not "
                     "before,",
                     "Keep each celebration that you have not shown as one item in the Open "
                     "part of `state.md`, and remove the item when you have shown the "
                     "celebration.",
                     "The order at the top of a reply: first the celebrations not yet shown, "
                     "then the question that Eric did not answer, then the summary after a "
                     "gap of about an hour."):
            self.assertIn(line, part)

    def flat_part(self, start, end):
        """Return one part of the made standing prompt, with its lines joined."""
        text = " ".join(self.made_text("impl/orch/ORCHESTRATOR.md").split())
        return text.split(start, 1)[1].split(end, 1)[0]

    def test_standing_prompt_runs_tasks_at_once_with_their_real_dependencies(self):
        # A ready implementer task must not wait on spec work it does not depend on,
        # and jig batch knows only the dependencies that the file names, so the part
        # on batches gives both rules, the second batch, the stopping line and the
        # watcher of each running row.
        part = self.flat_part("## Running a batch", "## Session rules")
        for rule in ("Do not hold a ready implementer task for spec work that it does not "
                     "depend on: start it at once, in its own batch when needed.",
                     "Name each real dependency in the depends-on IDs, also between tasks "
                     "of different roles. For example, an implementer task that reads new "
                     "vectors depends on the spec task that makes them.",
                     "A second batch runs only in accounts that no running batch uses.",
                     "Act on the line `stopping:` as on the stop line.",
                     "Pass the ID of each running row to the watcher, at each wake,",
                     "In `handoff.md`, name each running batch with its running units."):
            self.assertIn(rule, part)

    def test_standing_prompt_gives_work_to_each_idle_account(self):
        # An orchestrator left an account idle for hours while another account ran.
        # The part on batches must give every idle account work, or its reason in the
        # waiting file, before each wait and at a line idle: <account>, and must say
        # that an account that a running batch holds needs neither. It has no rule of
        # minutes at each start of the watcher, no rule of a gap between wakes, and
        # none of the time limit of held lines or of a free line; the minutes still go
        # into one start of the watcher only.
        part = self.flat_part("## Running a batch", "## Session rules")
        for rule in ("Before each wait, give every idle account work, or write in the "
                     "waiting file why it stays idle.",
                     "At a line `idle: <account>: ...`, give that account work, or write "
                     "in the waiting file why it stays idle.",
                     "An account that a running batch holds needs neither, because a row "
                     "of that batch can still start in it;"):
            self.assertIn(rule, part)
        whole = " ".join(self.made_text("impl/orch/ORCHESTRATOR.md").split())
        for withdrawn in ("at each start of the watcher, for each running unit",
                          "a gap of more than an hour", "free: <account>",
                          "JIG_HOLD_MINUTES"):
            self.assertNotIn(withdrawn, whole)
        self.assertIn("Give the minutes of a unit in one start of the watcher only, not "
                      "in each restart after it", whole)

    def test_restart_restates_the_last_message_to_eric_before_the_first_update(self):
        # A restart loses what the old session last told Eric unless the new one says
        # it again; the preferences and the session rules both hold the rule, with the
        # handoff section as the source and the update log or transcript after a crash.
        prefs = " ".join((ROOT / "prefs.md").read_text(encoding="utf-8").split())
        rules = self.flat_part("## Session rules", "## Escalation list")
        for text in (prefs, rules):
            self.assertIn("restates in full the last message that the previous session "
                          "gave Eric", text)
            self.assertIn("`Last message to Eric (previous session):`", text)
            self.assertIn("from `updates.log` or from the last transcript of the session",
                          text)
        self.assertIn("Before the rollover, write the full text of your last message to "
                      "Eric in the section \"Last message to Eric\" of `handoff.md`.", rules)

    def test_preferences_name_a_task_by_its_purpose_and_ask_for_a_link_for_each_mock(self):
        # Eric reads a task by what it does, so its ID comes only after it, in
        # parentheses; the example holds a placeholder, because lint A refuses a
        # unit ID in the product. A mock in the console alone is easy to miss.
        prefs = " ".join((ROOT / "prefs.md").read_text(encoding="utf-8").split())
        made = " ".join(self.made_text("impl/orch/ORCHESTRATOR.md").split())
        for text in (prefs, made):
            self.assertIn("A task in a message to Eric: its purpose first, and its ID in "
                          "parentheses after it, at every mention, also in lists and "
                          "tables,", text)
            self.assertIn("investigate caching problems (<ID>)", text)
            self.assertIn("Never a bare ID, and never the ID first.", text)
            self.assertIn("Every mock for Eric's review is a private claude.ai link, never "
                          "only a path or text in the console.", text)

    def test_preferences_give_the_big_picture_in_its_parts_and_order(self):
        # The answer to "big picture" has a fixed form: the goal and progress, one
        # table with three named columns, the items that wait for Eric, then the
        # table of what was done since his previous message, whose time state.md keeps.
        for text in (" ".join((ROOT / "prefs.md").read_text(encoding="utf-8").split()),
                     " ".join(self.made_text("impl/orch/ORCHESTRATOR.md").split())):
            self.assertIn("When Eric says \"big picture\", answer in this form", text)
            part = text.split("big picture\", answer in this form", 1)[1]
            places = [part.index(words) for words in
                      ("the goal of the project, the goal of the current phase, and how far "
                       "along the project is",
                       "One table with the columns `When`, `What was done` and `Outcome, "
                       "and why it matters`",
                       "The action items that wait for Eric",
                       "A second table with the same three columns")]
            self.assertEqual(places, sorted(places))
        state = self.made_text("impl/orch/state.md")
        self.assertIn("- Eric's messages:", state)

    def test_release_policy_skips_a_test_fault_and_ends_each_plan_with_a_cleanup(self):
        # A check that fails on a fault of a test must not hold a release, while a
        # fault of the product still does; and every release plan cleans the disk
        # after it without losing a record.
        policy = self.flat_part("## Release policy", "## Writing to Eric")
        for rule in ("A release check that fails on a fault of a test does not stop the "
                     "release.",
                     "a race, a time fault or a fixture fault.",
                     "When the check that fails is a row of `checks.tsv`, the release unit "
                     "skips it with the option `--skip-check <name>` of `prepare`",
                     "so there is no skip commit and no second release commit.",
                     "Only when the check that fails is not a row of `checks.tsv` (CI green "
                     "on the release commit, or the clean-clone proof)",
                     "in one commit that changes only test files, with its ledger entry",
                     "the file of the option `--entry`",
                     "says that the release unit uses the option only under this rule, and "
                     "says that the report names the skipped row.",
                     "A fault in the product still stops the release",
                     "Only a release prompt that names Eric's word for that release gives "
                     "the option `--no-ci-block` of `prepare`",
                     "The rule of a fault of a test does not give this option",
                     "The fix of the test, and the end of its skip, go to the backlog.",
                     "Each release plan, a patch too, ends with a cleanup task after the "
                     "release task, in each account that builds.",
                     "mutant and probe trees",
                     "It names each path that it deletes, with its size, in its report.",
                     "It keeps every record, history and input of the next task"):
            self.assertIn(rule, policy)
        prefs = " ".join((ROOT / "prefs.md").read_text(encoding="utf-8").split())
        self.assertIn("A release check that fails on a fault of a test is skipped, and a "
                      "fault in the product still stops the release.", prefs)
        self.assertIn("Each release plan, a patch too, ends with a cleanup task", prefs)
        self.assertIn("The first way to skip such a check is the option `--skip-check "
                      "<name>` of `prepare`, for a row of `checks.tsv`", prefs)
        self.assertIn("is only for a check that is not a row", prefs)
        self.assertNotIn("has no option for this rule", policy)

    def test_standing_prompt_counts_the_orchestrator_limits_above_the_harness_base(self):
        # The orchestrator's limits are the defaults of jig ctx, 400k and 430k above the
        # harness base, with no limit settings in the account and the base in the conf
        # file of the project; the prompt says how to measure the base, and that a change
        # of the harness needs a new base, not new limits. It names no limit of the
        # units, which have the same defaults.
        flat = self.made_text("impl/orch/ORCHESTRATOR.md")
        for rule in ("The limits of the orchestrator are 400k and 430k tokens above the "
                     "harness base, the default limits of `jig ctx`.",
                     "This account needs no `JIG_CTX_SOFT` and `JIG_CTX_HARD` settings, and "
                     "the base is the key `CTX_BASE` of `~/.config/jig/demo.conf` of this "
                     "account",
                     "Its first message is the one line `Reply with OK and nothing else.`",
                     "`jig ctx <tmux session>` prints it: its tokens are the base.",
                     "Write it only when this account has no `JIG_CTX_SOFT` and "
                     "`JIG_CTX_HARD` settings, or 400000 and 430000 in them, not fixed sums",
                     "A change of a plugin, a skill, an MCP server or a memory file changes "
                     "the harness: it needs a new base, not new limits."):
            self.assertIn(rule, flat)
        for old in ("at about 200k tokens: roll over", "The units keep",
                    "This account sets `JIG_CTX_SOFT"):
            self.assertNotIn(old, flat)

    def test_made_files_give_one_limit_for_every_role_and_size_each_task_for_it(self):
        # A new project's CLAUDE.md and ORCHESTRATOR.md say 400k and 430k, and name none
        # of the older figures 200k, 230k, 150k and 180k as a limit, because an
        # orchestrator that reads one of them may set its account back to it. The one
        # 200k left is the old limit that the planning rule of the bullet "Batches"
        # names. Neither file gives a limit setting to put in front of the watcher or
        # jig batch.
        claude = self.made_text("CLAUDE.md")
        path = self.home / "ws/src/demo-dev/impl/orch/ORCHESTRATOR.md"
        orchestrator = " ".join(path.read_text(encoding="utf-8").split())
        for text in (claude, orchestrator):
            self.assertIn("400k", text)
            self.assertIn("430k", text)
            for old in ("230k", "150k", "180k", "200000", "230000", "150000", "180000",
                        "JIG_UNIT_CTX", "JIG_CTX_SOFT=", "JIG_CTX_HARD="):
                self.assertNotIn(old, text)
        self.assertNotIn("200k", claude)
        planning = ("- Batches: take first the units that unblock the most later work. At "
                    "most 6 units per batch, every prompt written before the batch starts; "
                    "the first batch of a project is at most 2 hours. Size each task for a "
                    "context of up to 400k tokens: put the steps that read the same files "
                    "into one task, do not split work only to stay under the old limit of "
                    "200k, and give each task its expected minutes for that size.")
        self.assertEqual(orchestrator.count(planning), 1)
        self.assertEqual(orchestrator.count("200k"), 1)

    def test_standing_prompt_keeps_only_defects_likely_to_fail_as_must_fix(self):
        # A must-fix finding stops the loop for a fix unit, so a code defect earns it
        # only when it is likely to cause a failure; the rest waits in the backlog.
        made = " ".join(self.made_text("impl/orch/ORCHESTRATOR.md").split())
        self.assertIn("A code defect is a must-fix finding only when it is likely to cause "
                      "a future failure", made)
        self.assertNotIn("at the release commit", made)

    def test_standing_prompt_gives_the_readback_rule_of_a_block_in_plain_bash(self):
        # A block that Eric runs with bash writes no readback of its own, so the
        # orchestrator would never wake when it ends; the part on blocks tells it to send
        # the step file to jig readback from a trap on EXIT, to end a Ctrl-C or a kill
        # with its own code, and to keep secrets out.
        part = self.flat_part("## Blocks", "## Inbox")
        for line in ("Write such a block so that it sends its readback to `jig readback "
                     "demo <ID>` at each exit, also at an early one:",
                     "the block appends one line for each step to a temporary file of its "
                     "own, the name of the step and its exit code, and a trap on `EXIT` "
                     "sends that file to `jig readback demo <ID>`.",
                     "The traps `trap 'exit 130' INT` and `trap 'exit 143' TERM` make a "
                     "Ctrl-C end the block with 130 and a kill with 143:",
                     "The readback never holds a secret: no token, no password, and no "
                     "output of a command that can print one."):
            self.assertIn(line, part)

    def test_standing_prompt_reads_the_report_file_of_a_unit_that_stopped_at_exit_9(self):
        # A unit that could not push writes its report into the reviews directory, and
        # the orchestrator reads it there also when the wait ends with exit 9.
        part = self.flat_part("## Waiting on a session", "## Waiting on another project")
        self.assertIn("A unit that stopped with no report (exit 9): first read its progress "
                      "file with `jig cat demo <account> <ID>-progress.md`, and, when it "
                      "exists, its report `~/ws/reviews/demo/<ID>-report.md` with "
                      "`jig cat demo <account> <ID>-report.md`.", part)

    def test_preferences_hold_the_reply_rule_of_celebrations(self):
        # The preferences that every standing prompt includes hold the same rule: the
        # celebration at the top of the reply to Eric's next message, the item in
        # state.md, and the order at the top of a reply.
        text = " ".join((ROOT / "prefs.md").read_text(encoding="utf-8").split())
        for line in ("Show each celebration at the top of the reply to Eric's next "
                     "message, and not before,",
                     "Keep each celebration not yet shown as one item in the Open part of "
                     "`state.md`, and remove the item when you have shown it.",
                     "The order at the top of a reply: first the celebrations not yet "
                     "shown, then the question that Eric did not answer, then the summary "
                     "after a gap of about an hour."):
            self.assertIn(line, text)

    def test_standing_prompt_gives_the_tag_block_and_the_row_of_a_closed_loop(self):
        # An orchestrator of a new project must learn the tag block line and the exact
        # form of the table that jig tag reads, or the first revision tag is refused.
        # That holds also for the row of four cells, which closes a loop with a fix
        # unit in place of a second review.
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        for line in ("`BRANCH=<line> jig tag demo <tag> <commit>`, with `<line>` the `BRANCH` "
                     "of your conf file, `~/.config/jig/demo.conf`.",
                     "a row in the table under a Markdown heading with exactly the text "
                     "`Closed review loops` in `specs/00-status.md`.",
                     "The row is `| <document path> | <commit> | <ID> |`, with the document as "
                     "its path from the repo root",
                     "the commit that the review read,",
                     "`| <document path> | <commit> | <ID> | <fix ID> |`, with the fix unit's "
                     "commit;",
                     "the first line of `impl/log/<fix ID>-report.md` must be exactly `OK` "
                     "or start with `OK:`, and its `commits:` line must not be `none`.",
                     "at least one of the documents of the rows with that review ID and fix "
                     "ID must differ between the oldest commit that adds the findings file "
                     "and the commit to tag:",
                     "so the tag goes at or after the commit that adds the row."):
            self.assertIn(line, text)

    def test_made_claude_md_names_the_trace_commands_and_the_account_of_coverage(self):
        # A unit of a new project learns from the tool list which trace commands are its
        # own and which account runs the coverage row. Only Eric runs jig tag and jig run,
        # so that line is in the orchestrator's standing prompt, not in the tool list.
        text = self.made_text("CLAUDE.md")
        tools = text.split("## Tool list", 1)[1].split("## Project part", 1)[0]
        for line in ("and `jig trace gen` and `jig trace form` for the trace entries and the "
                     "ledger entry of its commits.",
                     "`jig recompute` and `jig trace coverage` are the commands of the rows "
                     "`recompute` and `coverage`, run only through `jig run-check` in the "
                     "specwriter account.",
                     "The spec unit that writes the first `specs/ids.tsv` adds the row "
                     "`coverage`."):
            self.assertIn(line, tools)
        for old in ("`jig tag`", "`jig run`", "run by the orchestrator"):
            self.assertNotIn(old, tools)

    def headings(self, name):
        path = self.home / "ws/src/demo-dev/impl/orch" / name
        return [line for line in path.read_text(encoding="utf-8").splitlines()
                if line.startswith("## ")]

    def test_state_file_has_the_five_parts_in_order(self):
        # A fresh orchestrator session learns the project's state from this file alone,
        # so a new project starts with every part it must keep.
        self.made()
        self.assertEqual(self.headings("state.md"),
                         ["## Current", "## Decisions by date", "## Open", "## Next units",
                          "## Pinned jig version"])
        text = (self.home / "ws/src/demo-dev/impl/orch/state.md").read_text(encoding="utf-8")
        for item in ("- Heads:", "- Running unit:", "- Last results:",
                     "- Fable sessions used this week:", "act by"):
            self.assertIn(item, text)

    def test_state_file_has_an_open_line_for_the_token_and_each_login(self):
        # A new project does not know when its credentials expire, so the Open part
        # holds one undated line for the push token and one for the claude.ai login of
        # each of the three accounts, and says how a known expiry is written: the
        # expiry, then the date to act, 7 days before it.
        self.made()
        text = (self.home / "ws/src/demo-dev/impl/orch/state.md").read_text(encoding="utf-8")
        open_part = text.split("## Open\n", 1)[1].split("\n## ", 1)[0]
        items = [line for line in open_part.splitlines() if line.startswith("- ")]
        self.assertEqual(items[1:], [
            "- The product push token (fine-grained, one copy in the file",
            f"- The claude.ai login of {ORCH}: expires not known, no date.",
            "- The claude.ai login of specwriter: expires not known, no date.",
            "- The claude.ai login of implementer: expires not known, no date."])
        self.assertIn("  `~/.config/jig/demo-token` of each implementer account,\n"
                      "  implementer; a renewal writes each copy): not made yet,\n"
                      "  expires not known, no date.\n- The claude.ai login", open_part)
        self.assertIn("`expires 2026-01-12, act by 2026-01-05`",
                      " ".join(open_part.split()))

    def test_standing_prompt_runs_another_accounts_check_last_before_prepare(self):
        # A release reads the exit file copy of a check that another account runs, so
        # the standing prompt puts the unit of that check last before the unit that runs
        # prepare, and runs it again when prepare fails on that check.
        text = self.made_text("impl/orch/ORCHESTRATOR.md")
        self.assertIn("A row of `checks.tsv` whose account is not implementer: `prepare` "
                      "does not run it, but reads the copy of its exit file that "
                      f"`jig run-check` writes in `{self.srv}/checks/demo/<name>.exit`", text)
        self.assertIn("Run that row in a unit of its account, whose prompt names the check, "
                      "as the last unit before the unit that runs `prepare`. When `prepare` "
                      "fails on that check, run that unit again, then the unit that runs "
                      "`prepare`.", text)

    def test_product_gets_the_ci_workflow_that_runs_make_check_on_every_push(self):
        # The product's first commit holds a GitHub Actions workflow whose trigger is
        # every push and whose last step runs make check at the root of the checkout.
        self.made()
        product = self.home / "ws/src/demo"
        workflow = product / ".github/workflows/ci.yml"
        lines = workflow.read_text(encoding="utf-8").splitlines()
        self.assertIn("on: push", lines)
        steps = [line.strip() for line in lines if line.strip().startswith(("- name:", "run:",
                                                                            "- uses:"))]
        self.assertEqual(steps[-2:], ["- name: make check", "run: make check"])
        tracked = run(["git", "-C", product, "ls-files", ".github"], env=self.env())
        self.assertEqual(tracked.stdout, ".github/workflows/ci.yml\n")

    def test_checks_directories_take_the_group_of_the_root_with_setgid(self):
        # The srv root has no checks/ yet. jig new makes checks/ and checks/demo/, both
        # mode 2775 and in the group of the root, so that another account's check can
        # leave its exit file copy there for the implementer. A second run keeps them.
        self.made()
        for path in (self.srv / "checks", self.srv / "checks/demo"):
            self.assertTrue(path.is_dir(), path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o2775, path)
            self.assertEqual(path.stat().st_gid, self.srv.stat().st_gid, path)
        again = self.new(PROJECT)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn(f"kept {self.srv / 'checks/demo'}", again.stdout)

    def test_checks_directory_of_the_root_that_exists_is_kept(self):
        # A host where another project made checks/ already: jig new keeps its mode and
        # makes only the project's directory in it.
        (self.srv / "checks").mkdir(mode=0o755)
        (self.srv / "checks").chmod(0o755)
        result = self.made()
        self.assertIn(f"kept {self.srv / 'checks'}", result.stdout)
        self.assertEqual(stat.S_IMODE((self.srv / "checks").stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE((self.srv / "checks/demo").stat().st_mode), 0o2775)

    def test_checks_path_that_is_a_file_refuses(self):
        # checks/demo is a plain file: jig new names it and stops, and leaves the file.
        (self.srv / "checks").mkdir()
        (self.srv / "checks/demo").write_text("x\n", encoding="utf-8")
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(f"cannot make {self.srv / 'checks/demo'}", result.stderr)
        self.assertEqual((self.srv / "checks/demo").read_text(encoding="utf-8"), "x\n")

    def test_handoff_file_has_what_was_in_hand_and_what_comes_first(self):
        # The section for the last message to Eric lets the next session restate it;
        # the part on work in hand names each running batch with its running units.
        self.made()
        self.assertEqual(self.headings("handoff.md"),
                         ["## Session", "## In hand", "## Last message to Eric",
                          "## First for the next session"])
        flat = " ".join(self.made_text("impl/orch/handoff.md").split())
        self.assertIn("While batches run, name for each running batch its batch file, its "
                      "output file, the pid of its `jig batch` and each of its running "
                      "units.", flat)
        self.assertIn("The full text of the last message that this session gave Eric, "
                      "written before the rollover.", flat)

    def test_standing_prompt_rolls_over_only_at_exit_3_or_4_and_never_at_a_batch_boundary(self):
        # The rules for jig ctx exit 3 and exit 4 stay as they are, and the only
        # sentence that names a rollover beside a batch boundary is the one that rules
        # the rollover there out.
        flat = self.made_text("impl/orch/ORCHESTRATOR.md")
        only = "Roll over only when `jig ctx` exits 3 or 4, never at a batch boundary."
        for rule in ("3, at the soft limit, 400k tokens above the harness base: roll over. "
                     "Start no new step. Finish the step "
                     "in hand, write `state.md` and `handoff.md`, commit them, and end the "
                     "session",
                     "4, at the hard limit, 430k tokens above the harness base: exit after "
                     "the current tool call. Stop every "
                     "background shell and the watcher, but not a detached `jig batch`, then "
                     "run `jig orch demo rollover`.", only):
            self.assertIn(rule, flat)
        both = [sentence for sentence in re.split(r"(?<=\.)\s+(?:- )?", flat)
                if "batch boundary" in sentence and "roll" in sentence.lower()]
        self.assertEqual(both, [only])

    def test_standing_prompt_upgrades_jig_at_the_batch_boundary_before_the_next_batch(self):
        # At a batch boundary the orchestrator reads the change log and upgrades there,
        # before the next batch, and leaves no upgrade to the next session.
        flat = self.made_text("impl/orch/ORCHESTRATOR.md")
        for rule in ("At every batch boundary, before you start the next batch, run "
                     "`jig changelog --since <pinned>`",
                     "When it prints a newer version, run `jig upgrade demo <version>` with "
                     "the newest version at that batch boundary, before you start the next "
                     "batch.",
                     "Do not keep the upgrade in `handoff.md` for the next session."):
            self.assertIn(rule, flat)

    def test_handoff_file_names_no_batch_boundary_and_no_upgrade_for_the_next_session(self):
        # A session ends only at a context limit, and the one sentence on an upgrade
        # keeps it out of the items for the next session.
        flat = self.made_text("impl/orch/handoff.md")
        self.assertNotIn("batch boundary", flat.lower())
        self.assertIn("and why: the soft context limit (`jig ctx` exit 3) or the hard "
                      "context limit (exit 4). No rollover yet.", flat)
        upgrades = [sentence for sentence in re.split(r"(?<=\.)\s+", flat)
                    if "upgrade" in sentence.lower()]
        self.assertEqual(upgrades, ["A jig upgrade is never an item here: run it when a batch "
                                    "ends, before the next batch starts."])

    def test_standing_prompt_asks_at_the_kickoff_for_the_section_directories(self):
        # The kickoff part of the standing prompt names the section "Directories" and
        # its line form, so that the orchestrator of a new project asks for the extra
        # folders of each account.
        flat = self.made_text("impl/orch/ORCHESTRATOR.md")
        kickoff = flat[flat.index("- Kickoff:"):flat.index("- Project profile:")]
        for text in ("the extra folders of each account, when there are any.",
                     'Record them in the section "Directories" of the kickoff record: the '
                     "line `## Directories`, then one line `<account>: <folder>` for each "
                     "folder.",
                     "The account is `orchestrator`, `specwriter` or `implementer`; the "
                     "folder is an absolute path, or a path that starts with `~/` for the "
                     "home of that account."):
            self.assertIn(text, kickoff)

    def test_session_rules_name_the_watcher_as_the_only_wait_in_six_lines(self):
        # One bullet of the session rules says that the watcher is the only wait and
        # already prints the end of a batch, rules out a loop on pgrep, and tells the
        # line of the end-of-turn hook from the wake line of the supervisor, each by
        # the start of the text that jig prints. It fits in 6 lines of the file, and
        # the supervisor is said to type only the wake line.
        self.made()
        raw = (self.home / "ws/src/demo-dev/impl/orch/ORCHESTRATOR.md").read_text(
            encoding="utf-8")
        rules = raw.split("## Session rules", 1)[1].split("\n## ", 1)[0]
        start = rules.index("- The watcher is the only wait")
        bullet = rules[start:].split("\n- ", 1)[0].rstrip("\n")
        self.assertLessEqual(len(bullet.splitlines()), 6)
        flat = " ".join(bullet.split())
        for text in ("The watcher is the only wait, and runs at every end of a turn.",
                     "It already prints the end of a batch, `batch: <batch file> ended: "
                     "<code>`, so no other wait on a batch is needed.",
                     "Never run a loop on `pgrep` of a pattern, by hand or in a script.",
                     "`No event watcher runs. ...` is the line of jig's end-of-turn hook: "
                     "start the watcher now.",
                     "`jig: no event watcher runs since ...` is the supervisor's wake line: "
                     "act on the last lines that the watcher printed, then start it again."):
            self.assertIn(text, flat)
        # The quoted starts are the lines that the hook and the loop really print.
        hook = (ROOT / "lib" / "jig_unit_state.py").read_text(encoding="utf-8")
        loop = (ROOT / "libexec" / "jig-orch").read_text(encoding="utf-8")
        self.assertIn('"No event watcher runs. Start it', hook)
        self.assertIn('"jig: no event watcher runs since {since}.', loop)
        self.assertIn("The supervisor types only the wake line into this session:",
                      " ".join(rules.split()))

    def test_standing_prompt_reads_each_held_report_and_commits_once_for_them(self):
        # The watcher holds the OK report lines of the rows of a running batch. The
        # standing prompt says so where the orchestrator reads it: the durable state is
        # committed once for the held reports, each held report is read at the wake,
        # the rows that start while lines are held get no unit ID in the watcher, and
        # the end of a turn does not ask for their IDs.
        flat = self.made_text("impl/orch/ORCHESTRATOR.md")
        durable = flat[flat.index("## Durable state"):flat.index("## Unit rules")]
        units = flat[flat.index("## Unit rules"):flat.index("## Waiting on a session")]
        turn = flat[flat.index("## The end of a turn"):flat.index("## Running a batch")]
        batch = flat[flat.index("## Running a batch"):flat.index("## Session rules")]
        self.assertIn("committed after every unit, and for the reports of held report "
                      "lines (Running a batch) once, at the wake that prints them:", durable)
        self.assertIn("Read the newest report, and at a wake each report of the held "
                      "report lines that it printed (Running a batch),", units)
        self.assertIn("the watcher runs with the ID of each running unit, except a row "
                      "that a batch started while the watcher held report lines;", turn)
        for text in ("The watcher holds a line `report: <ID> OK` (or `OK: <note>`) of a "
                     "row of a running `jig batch`:",
                     "The watcher prints the held lines with the next line that it does "
                     "not hold, or when the batch of a held line no longer runs.",
                     "A held line stays after the mark,",
                     "A report of a unit that no running batch names wakes you at once.",
                     "At a wake, read each report of the held lines that it printed, not "
                     "only the newest, and commit `impl/orch/` once for them.",
                     "While lines are held, `jig batch` starts the next rows and runs its "
                     "own `jig wait` on each, so give the watcher no unit ID for them:",
                     "its line `stopping:` or `ended:` then wakes you.",
                     "Pass the ID of each running row to the watcher, at each wake, but "
                     "not a row that started while the watcher held report lines."):
            self.assertIn(text, batch)

    def test_standing_prompt_template_has_the_orchestrator_row_of_the_spec(self):
        # The full orchestrator row is the row of the spec's table, with the account names
        # as placeholders, without the spec's citations and without the clause on another
        # project's move; it stands in the standing prompt, under the head of the table.
        # CLAUDE.md, which every task loads, holds a short row that points there. On
        # failure the message names where the row of the spec was read.
        row, source = spec_orchestrator_row()
        head = "| Role | Account | Reads | Writes | Never |\n| --- | --- | --- | --- | --- |\n"
        standing = (ROOT / "templates/new/dev/impl/orch/ORCHESTRATOR.md").read_text(
            encoding="utf-8")
        rows = [line for line in standing.splitlines() if line.startswith("| Orchestrator | ")]
        self.assertEqual(rows, [as_template_row(row)], source)
        self.assertIn(head + as_template_row(row) + "\n", standing)
        template = (ROOT / "templates/new/dev/CLAUDE.md").read_text(encoding="utf-8")
        rows = [line for line in template.splitlines() if line.startswith("| Orchestrator | ")]
        self.assertEqual(rows, ["| Orchestrator | @ORCH@ | its list is in "
                                "`impl/orch/ORCHESTRATOR.md` | prompts, answers in "
                                "`QUESTIONS.md`, `CLAUDE.md` | product code, spec text, the "
                                "reference, a tag |"])
        self.assertIn(head + rows[0] + "\n", template)
        self.assertIn("\n\nA reviewer is a fresh session in an existing account. It writes a "
                      "findings\nfile and edits nothing else.\n\n## Clean-room rules\n",
                      template)

    def test_standing_prompt_holds_the_preferences_text_and_the_rollover_rules(self):
        # The preferences file's text, without its title, stands in the standing prompt
        # in place of its name, so the orchestrator has it without reading another file.
        self.made()
        path = self.home / "ws/src/demo-dev/impl/orch/ORCHESTRATOR.md"
        orchestrator = path.read_text(encoding="utf-8")
        body = (ROOT / "prefs.md").read_text(encoding="utf-8").split("\n", 1)[1].strip()
        self.assertIn("ASD-STE100", body)
        self.assertIn("\n## Writing to Eric\n\n" + body + "\n\n", orchestrator)
        self.assertNotIn("# Eric's standing preferences", orchestrator)
        self.assertEqual(orchestrator.count("ASD-STE100"), 1)
        self.assertNotIn("will be in `prefs.md`", orchestrator)
        flat = " ".join(orchestrator.split())
        for rule in ("After each step, run `jig ctx`.",
                     "3, at the soft limit, 400k tokens above the harness base: roll over.",
                     "4, at the hard limit, 430k tokens above the harness base: exit after "
                     "the current tool call.",
                     "a rollover does not affect it",
                     "Its first message to the console is its first update: a summary of "
                     "the last session and the next steps, which cites the commit of "
                     "`handoff.md`."):
            self.assertIn(rule, flat)
        self.assertNotIn("120k", orchestrator)
        self.assertNotIn("about 150k", orchestrator)

    def test_made_claude_md_has_the_comment_standard_with_rules_a_to_g(self):
        # A new project's CLAUDE.md must hold the comment rules in full, because the
        # implementer's prompt names that section and nothing else carries the rules.
        self.made()
        text = (self.home / "ws/src/demo-dev/CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("\n## Comment standard\n", text)
        section = text.split("\n## Comment standard\n", 1)[1].split("\n## ", 1)[0]
        flat = " ".join(section.split())
        self.assertIn("Every comment in the product is written for this reader: a competent "
                      "maintainer who has never seen the specs, the process or the `-dev` repo.",
                      flat)
        for rule in (
                "- a. Full sentences. The purpose first, then the detail.",
                "- b. Explain a project term at its first use in a file, or name the item "
                "that defines it.",
                "- c. Give the reason for anything a reader would not expect: which failure "
                "it prevents.",
                "- d. A test comment says the situation it sets up and the result it expects.",
                "- e. No comment that only repeats the item's name. No comment is better "
                "than a weak one.",
                "- f. Use code identifiers or plain words, never the spec's names for "
                "operations or states.",
                "- g. No rule IDs, spec sections or process words. The link from a rule to "
                "the code lives in the `-dev` repo."):
            self.assertIn(rule, flat)
        # jig validate prompt refuses a prompt that does not name this section, so the
        # rule on the ROLE line needs no paragraph here, and rule g is the last line.
        self.assertTrue(flat.endswith("the code lives in the `-dev` repo."), flat)
        self.assertNotIn("Every prompt whose first line names the implementer account", text)
        rules = " ".join(text.split())
        self.assertIn("Test names are plain words and carry no control ID.", rules)
        self.assertIn("The commit-msg hook checks messages with the patterns of the first "
                      "bullet only, not with these", rules)

    def test_made_claude_md_has_the_commit_message_standard_after_the_comment_standard(self):
        # A new project's CLAUDE.md holds the commit message rules a to e in full, in
        # the section right after the comment rules, because the implementer's prompt
        # names that section and jig validate prompt refuses one that does not. Its
        # opening says that the history is written for a public reader, which holds
        # for a private product too, and no longer that the history is public.
        self.made()
        text = (self.home / "ws/src/demo-dev/CLAUDE.md").read_text(encoding="utf-8")
        headings = [line for line in text.splitlines() if line.startswith("## ")]
        self.assertIn("## Commit message standard", headings)
        place = headings.index("## Comment standard")
        self.assertEqual(headings[place + 1], "## Commit message standard", headings)
        section = text.split("\n## Commit message standard\n", 1)[1].split("\n## ", 1)[0]
        flat = " ".join(section.split())
        self.assertTrue(flat.startswith(
            "Every commit message in the product is written for the reader of the comment "
            "standard: a competent maintainer who has never seen the specs, the process or "
            "the `-dev` repo. The history of the product is written for a public reader, "
            "because a private product can become public later."), flat)
        self.assertNotIn("The history of the product is public.", flat)
        for rule in (
                "- a. The subject says what the commit changes, in the imperative (\"Add\", "
                "\"Fix\", \"Read\"), in at most 72 characters, with no period at the end.",
                "- b. When the reason is not plain from the subject, a blank line and then a "
                "body: why the change was needed and which failure it prevents, in full "
                "sentences, with lines of at most 72 characters.",
                "- c. No unit IDs, rule IDs, finding numbers, spec sections or process words. "
                "The link from a rule to the commit lives in the `-dev` repo.",
                "- d. No padding: no praise of the change, no list of the tests that pass, and "
                "no retelling of the diff line by line.",
                "- e. The trailers are the ones of the product repo rules, and nothing hides "
                "that an AI wrote the code."):
            self.assertIn(rule, flat)
        # The rule that the ROLE line names this section lives in jig validate prompt,
        # which refuses a prompt without it, so the section ends with rule e.
        self.assertTrue(flat.endswith("nothing hides that an AI wrote the code."), flat)

    def test_make_check_exits_0_in_both_repos_while_empty(self):
        # A new project has no trace and no ID classes yet, and both checks pass. The
        # jig on PATH is this tree's dispatcher, and the empty install root leaves it no
        # installed version to choose, so the sidecar check runs this tree's trace tool.
        self.made()
        dev = self.home / "ws/src/demo-dev"
        no_install = self.tmp / "no-install"
        no_install.mkdir()
        env = self.env(PATH=f"{ROOT / 'bin'}:{os.environ['PATH']}", JIG_ROOT=str(no_install))
        product = self.home / "ws/src/demo"
        for repo in (dev, product):
            result = run(["make", "-C", repo, "check"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            if repo == dev:
                self.assertIn("jig trace check\n", result.stdout)
            else:
                self.assertIn("comment-lint: clean", result.stdout)
        hooks = run(["git", "-C", product, "config", "core.hooksPath"], env=self.env())
        self.assertEqual(hooks.stdout.strip(), "hooks")
        # The hooks are live. The term check of the pre-commit hook finds nothing in the
        # new product, and the commit-msg hook then refuses a message with a private term.
        bad = run(["git", "-C", product, "commit", "--allow-empty", "-q", "-m",
                   f"Talk about {HOST}"], env=env)
        self.assertNotEqual(bad.returncode, 0)
        self.assertNotIn("jig pre-commit hook", bad.stderr)
        self.assertIn(HOST, bad.stderr)

    def test_new_product_holds_the_comment_lint_under_its_neutral_names_only(self):
        # The product of a new project tracks each file of the comment lint under its
        # neutral name, and no tracked file has an old name in its path or its text. Its
        # Makefile runs the lint with the target comment-lint, and the target of the old
        # name is gone.
        self.made()
        product = self.home / "ws/src/demo"
        tracked = run(["git", "-C", product, "ls-files"], env=self.env()).stdout.split()
        for name in ("tools/comment-lint.sh", "lib/comment_lint.py", "lib/record_ids.py",
                     "lib/sibling_clones.py", "hooks/commit-msg",
                     "tools/comment-lint-patterns.txt", "Makefile"):
            self.assertIn(name, tracked)
        self.assertEqual([name for name in tracked if OLD_LINT_NAME.search(name)], [])
        self.assertEqual([found for name in tracked
                          for found in lines_with(OLD_LINT_NAME, product / name)], [])
        makefile = (product / "Makefile").read_text(encoding="utf-8")
        self.assertIn("\ncheck: deps hook test comment-lint\n", makefile)
        self.assertIn("\ncomment-lint:\n\ttools/comment-lint.sh\n", makefile)
        new = run(["make", "-C", product, "comment-lint"], env=self.env())
        self.assertEqual(new.returncode, 0, new.stdout + new.stderr)
        self.assertIn("comment-lint: clean", new.stdout)
        old = run(["make", "-C", product, "lint-a"], env=self.env())
        self.assertEqual(old.returncode, 2, old.stdout + old.stderr)
        self.assertIn("No rule to make target", old.stderr)

    def test_made_claude_md_names_the_comment_lint_by_its_neutral_names_only(self):
        # A worker of a new project looks for the comment lint in the files that the
        # CLAUDE.md names, so the rule and the tool line name the files that the product
        # holds. Each stands once, whole, in its section, and no line has an old name.
        self.made()
        path = self.home / "ws/src/demo-dev/CLAUDE.md"
        text = path.read_text(encoding="utf-8")
        rule = """
- Lint A, the comment lint of the product (`tools/comment-lint.sh`), runs
  in `make check` and reads comments and docs for the patterns of the
  first bullet. In comments and docs only, it also refuses wording that
  sends the reader to another document instead of explaining: the
  section sign, a section number, a pointer to a rule above or below, a
  bare appeal to what is required, and a step or case number that labels
  a line. `lib/comment_lint.py` holds the exact patterns. The commit-msg
  hook checks messages with the patterns of the first bullet only, not
  with these, and allows only the trailers `Co-Authored-By` and
  `Claude-Session`. `make check` installs the hook.
- """
        tool = """
- `make check` in the product: dependencies, hook install, tests, lint A
  (`tools/comment-lint.sh`).
- """
        for heading, bullet in (("Product repo rules", rule), ("Tool list", tool)):
            section = text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]
            self.assertEqual(section.count(bullet), 1, section)
        self.assertEqual(lines_with(OLD_LINT_NAME, path), [])

    def test_files_that_every_product_gets_hold_no_word_of_the_process(self):
        # A product can become public, so the files that jig new copies into it, and the
        # pattern file of jig in the same form, must make sense to a reader who knows
        # neither jig nor its process.
        paths = [ROOT / name for name in lint_files()]
        self.assertIn(ROOT / "lib" / "comment_lint.py", paths)
        template = sorted(path for path in PRODUCT_TEMPLATE.rglob("*") if path.is_file())
        self.assertIn(PATTERN_TEMPLATE, template)
        paths += template + [ROOT / "tools" / "comment-lint-patterns.txt"]
        self.assertEqual([found for path in paths
                          for found in lines_with(PROCESS_WORD, path)], [])

    def test_search_for_process_words_finds_each_word_and_no_code_name(self):
        # Each line below holds one word that the search must find, so that an empty
        # result on the real files means that the word is not there. A name in the code
        # that only contains such a word passes.
        sample = self.tmp / "sample.txt"
        for word in ("Jig", "prompt", "Unit", "account", "approval", "implementer",
                     "Orchestrator", "specwriter", "Lint a", "-dev clone", "~/ws/src/demo",
                     "block name", "tools/lint-a.sh", "import lint_a", "jig_ids.py",
                     "jig_clones.py"):
            sample.write_text(f"# see the {word} here\n", encoding="utf-8")
            self.assertEqual(len(lines_with(PROCESS_WORD, sample)), 1, word)
        sample.write_text("UNIT_ID.fullmatch(text)  # comment_lint, accounting, promptly\n",
                          encoding="utf-8")
        self.assertEqual(lines_with(PROCESS_WORD, sample), [])

    def test_new_installs_the_pre_commit_hook_after_the_first_commit(self):
        # The seed product clone gets jig's pre-commit hook at the hooks path in its work
        # tree. The first commit does not hold it, the exclude file keeps it out of the
        # product, and the clone stays clean.
        self.made()
        product = self.home / "ws/src/demo"
        hook = product / "hooks/pre-commit"
        self.assertEqual(hook.read_bytes(), (ROOT / "hooks" / "pre-commit").read_bytes())
        self.assertTrue(os.access(hook, os.X_OK))
        named = run(["git", "-C", product, "rev-parse", "--git-path", "hooks/pre-commit"],
                    env=self.env())
        self.assertEqual(named.stdout.strip(), "hooks/pre-commit")
        first = run(["git", "-C", product, "show", "--name-only", "--format=", "HEAD"],
                    env=self.env()).stdout.split()
        self.assertIn("hooks/commit-msg", first)
        self.assertNotIn("hooks/pre-commit", first)
        exclude = (product / ".git/info/exclude").read_text(encoding="utf-8").splitlines()
        self.assertIn("/hooks/pre-commit", exclude)
        status = run(["git", "-C", product, "status", "--porcelain"], env=self.env())
        self.assertEqual(status.stdout, "")
        # The product tracks lint A's commit-msg hook at the path of jig's commit-msg
        # hook: that file stays, and no exclude line names it.
        self.assertEqual((product / "hooks/commit-msg").read_bytes(),
                         (ROOT / "hooks" / "commit-msg").read_bytes())
        self.assertNotIn("/hooks/commit-msg", exclude)

    def test_checks_template_gives_the_new_project_the_row_terms(self):
        # The row runs the term check of the new project in the implementer account.
        self.made()
        text = (self.home / "ws/src/demo-dev/checks.tsv").read_text(encoding="utf-8")
        rows = [line.split("\t") for line in text.splitlines()]
        self.assertIn(["terms", "jig terms check demo", "implementer", "60"], rows)

    def test_pattern_template_holds_the_process_ids_of_the_module(self):
        # The template that jig new copies holds exactly the process ID patterns of the
        # shared module, with the other parts empty.
        self.assertEqual(pattern_file_differences(PATTERN_TEMPLATE), [])

    def test_pattern_template_check_fails_on_a_changed_pattern(self):
        # A copy of the template with one process ID pattern changed, and one with a
        # pattern left out, each differs from the module, and the comparison says so.
        text = PATTERN_TEMPLATE.read_text(encoding="utf-8")
        first = record_ids.PROCESS_ID_PATTERNS[0]
        for changed in (text.replace(f"\n{first}\n", "\nD-[0-9]\n", 1),
                        text.replace(f"\n{first}\n", "\n", 1)):
            self.assertNotEqual(changed, text)
            copy = self.tmp / "comment-lint-patterns.txt"
            copy.write_text(changed, encoding="utf-8")
            self.assertNotEqual(pattern_file_differences(copy), [])

    def test_second_run_changes_nothing(self):
        first = self.made()
        before = self.snapshot()
        second = self.new(PROJECT)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.snapshot(), before)
        self.assertNotIn("made ", second.stdout)
        self.assertEqual(first.stdout.splitlines()[-2:], second.stdout.splitlines()[-2:])

    def test_new_writes_jigs_hooks_into_each_account_and_keeps_its_other_settings(self):
        # The implementer's settings hold a key and a Stop hook of their own and an
        # older hook of jig; the other accounts have none. After jig new each account
        # holds every hook of jig once, the implementer's own key and hook stay, and
        # the older hook of jig is gone.
        own = {"type": "command", "command": "notify-done"}
        old = {"type": "command", "command": "python3 /old/lib/jig_unit_state.py idle"}
        settings = self.account("implementer") / ".claude" / "settings.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"model": "opus", "hooks": {
            "Stop": [{"hooks": [own]}, {"hooks": [old]}]}}), encoding="utf-8")
        result = self.made()
        for home in (self.home, self.account("specwriter"), self.account("implementer")):
            path = home / ".claude" / "settings.json"
            written = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(jig_unit_state.missing_hooks(written), [], home)
            self.assertIn(f"made {path} hooks", result.stdout)
        written = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(written["model"], "opus")
        self.assertEqual(written["hooks"]["Stop"][0], {"hooks": [own]})
        # Beside the account's own hook: jig's idle hook, then its end-of-turn hook.
        self.assertEqual([group["hooks"][0]["command"].split()[-1]
                          for group in written["hooks"]["Stop"][1:]], ["idle", "guard"])
        self.assertNotIn("/old/", json.dumps(written))
        again = self.new(PROJECT)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(again.stdout.count(" hooks\n"), 3, again.stdout)
        self.assertEqual(again.stdout.count("settings.json hooks"), 3)
        self.assertNotIn("made ", again.stdout)

    def test_account_part_writes_the_hooks_as_the_module_of_jig_start_does(self):
        # The account part holds its own copy of the hooks, because jig new sends it
        # alone. For settings with others' hooks, a copy of jig's and an older one,
        # it must give the result of lib/jig_unit_state.py, which jig start checks.
        namespace = {"__name__": "jig_new_account"}
        text = (ROOT / "libexec" / "jig-new-account").read_text(encoding="utf-8")
        exec(compile(text, "jig-new-account", "exec"), namespace)
        older = {"type": "command", "command": "python3 /old/lib/jig_unit_state.py tool"}
        cases = ({}, {"hooks": {}}, jig_unit_state.with_hooks({"x": 1}),
                 {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
                     {"type": "command", "command": "guard"}, older]}],
                     "Notification": [{"hooks": [older]}], "Stop": []}})
        for settings in cases:
            self.assertEqual(namespace["with_unit_hooks"](settings, "settings.json"),
                             jig_unit_state.with_hooks(settings), settings)

    def test_bad_name_refuses(self):
        before = self.snapshot()
        for name in ("Demo", "a b", "-x", "x-", "x--y", "1x", "x-dev", "../x", "x/y", "",
                     "a" * 25, "x;rm"):
            result = self.new(name)
            self.assertEqual(result.returncode, 1, name)
            self.assertIn("not a project name", result.stderr, name)
        self.assertEqual(self.snapshot(), before)

    def test_existing_project_is_not_overwritten(self):
        kept = self.srv / "blocks" / PROJECT / "x.sh"
        kept.parent.mkdir()
        kept.write_text("keep\n", encoding="utf-8")
        before = self.snapshot()
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1)
        self.assertIn("jig new did not make it", result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_a_directory_at_the_place_of_the_product_clone_is_not_overwritten(self):
        # ~/ws/src/demo exists on its own, with no -dev clone beside it: jig new refuses
        # with one line that names it, and changes nothing.
        kept = self.home / "ws" / "src" / PROJECT / "notes.txt"
        kept.parent.mkdir(parents=True)
        kept.write_text("keep\n", encoding="utf-8")
        before = self.snapshot()
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.splitlines(),
                         [f"jig new: project {PROJECT} exists ({kept.parent}) and jig new "
                          "did not make it; nothing is overwritten"])
        self.assertEqual(self.snapshot(), before)

    def test_a_product_clone_left_by_a_stopped_run_is_refused_with_a_way_out(self):
        # A run that stopped between its two moves left ~/ws/src/demo with no -dev
        # clone beside it, and its marker tells the rerun that jig new started the
        # project. The rerun gets as far as making the clones, refuses there with one
        # line that names the directory and says it may be removed, and changes nothing:
        # it never moves its new clone onto the old one.
        self.made()
        shutil.rmtree(self.home / "ws" / "src" / f"{PROJECT}-dev")
        product = self.home / "ws" / "src" / PROJECT
        self.assertTrue((self.srv / "blocks" / PROJECT / ".jig-new").is_file())
        before = self.snapshot()
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr.splitlines(),
                         [f"jig new: {product} exists with no {PROJECT}-dev beside it; "
                          "nothing is overwritten (if a stopped jig new left it, remove it "
                          "and run jig new again)"])
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_project_name_that_is_a_file_is_not_overwritten(self):
        (self.srv / "in" / PROJECT).write_text("a file\n", encoding="utf-8")
        before = self.snapshot()
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not a directory", result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_block_has_the_first_and_last_line_form_and_no_placeholder(self):
        result = self.made()
        block = self.srv / "blocks/demo/new.sh"
        text = block.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual(lines[0], f"# new  as {OWNER} on {HOST} — role: owner")
        self.assertEqual(lines[-1], "# end new")
        self.assertEqual([line for line in lines if len(line) >= 75], [])
        self.assertIsNone(PLACEHOLDER.search(text), PLACEHOLDER.search(text))
        self.assertIn("--- readback new", text)
        self.assertEqual(text.count("git clone -q -b 0.1"), 1)
        self.assertIn("-u origin/0.1 0.1", text)
        self.assertIn("# Readback. Expected:", text)
        self.assertIn("Not checked:", text)
        for line in lines:
            command = line.strip()
            if re.match(r"(gh|ssh|git) ", command) and not command.endswith("\\"):
                self.assertRegex(command, r"</dev/(null|tty)|<<|< ", command)
        for home in (self.home, self.account("specwriter")):
            self.assertIn(f"={home}\n", text)
        self.assertIn(f"IMPL_HOMES=({self.account('implementer')})\n", text)
        self.assertEqual(run(["bash", "-n", block]).returncode, 0)
        if shutil.which("shellcheck"):
            checked = run(["shellcheck", "-s", "bash", block])
            self.assertEqual(checked.returncode, 0, checked.stdout)
        digest = hashlib.sha256(block.read_bytes()).hexdigest()[:8]
        self.assertEqual(result.stdout.splitlines()[-2:],
                         [f"# as {OWNER} on {HOST}", f"jig run demo new {digest}"])

    def block_step(self, number):
        """The text of one step of the block, from its first line to the next step's."""
        text = (self.srv / "blocks/demo/new.sh").read_text(encoding="utf-8")
        return text[text.index(f'echo "step {number}:'):text.index(f'echo "step {number + 1}:')]

    def test_block_first_push_reaches_a_bare_remote_with_every_branch(self):
        self.made()
        dev = self.home / "ws/src/demo-dev"
        remote = self.tmp / "remote"
        for repo in ("demo-dev", "demo"):
            made = run(["git", "init", "-q", "--bare", remote / f"{repo}.git"], env=self.env())
            self.assertEqual(made.returncode, 0, made.stderr)
        # The ssh double reaches the orchestrator's account, which is this test's home.
        (self.fake / "accounts" / ORCH).symlink_to(self.home)
        prelude = (f"set -eu -o pipefail\nP={PROJECT}\nORCH={ORCH}\nURL={remote}\n"
                   f"G=(git)\nT={self.tmp}/t\nmkdir -p \"$T\"\n")
        env = self.env(FAKE=str(self.fake), GIT_SSH_COMMAND=str(self.ssh),
                       GIT_SSH_VARIANT="simple")
        for word in ("made", "kept"):
            result = run(["bash", "-c", prelude + self.block_step(4)], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(f"push demo-dev {word}\npush demo {word}\n", result.stdout)
        for repo, source in (("demo-dev", dev), ("demo", self.home / "ws/src/demo")):
            bare = remote / f"{repo}.git"
            heads = run(["git", "-C", bare, "for-each-ref", "--format=%(refname:short)",
                         "refs/heads"], env=self.env())
            self.assertEqual(sorted(heads.stdout.split()), ["0.1", "master"], repo)
            for branch in ("0.1", "master"):
                pushed = run(["git", "-C", bare, "rev-parse", branch], env=self.env())
                seeded = run(["git", "-C", source, "rev-parse", branch], env=self.env())
                self.assertEqual(pushed.stdout, seeded.stdout, f"{repo} {branch}")

    def run_settings_step(self):
        """Run the block's header, step 7 and the status line readback on fixture accounts.

        ssh is replaced by a shell function that runs the command in the account's
        fixture home, and tmux by a double that does nothing, so no real account,
        session or tmux server is touched.
        """
        text = (self.srv / "blocks/demo/new.sh").read_text(encoding="utf-8")
        header = text[text.index("set -eu"):text.index('echo "step 1:')]
        step = text[text.index('echo "step 7:'):text.index('echo "step 8:')]
        start = text.index('echo "--- readback new"')
        readback = text[start:text.index('  echo "$a head', start)]
        readback = readback[:readback.rindex("for a in")]
        fake_ssh = ('ssh() {\n  while [ "$1" = -o ]; do shift 2; done\n  local home="$FAKE/accounts/${1%@*}"\n'
                    '  shift\n  (cd "$home" && HOME="$home" bash -c "$*")\n}\n')
        tmux = self.bin_dir / "tmux"
        tmux.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        tmux.chmod(0o755)
        env = self.env(FAKE=str(self.fake), PATH=f"{self.bin_dir}:{os.environ['PATH']}",
                       TMUX_TMPDIR=str(self.tmp), TMPDIR=str(self.tmp))
        return run(["bash", "-c", header + fake_ssh + step + readback], env=env)

    def settings(self, account):
        path = self.account(account) / ".claude/settings.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_block_sets_the_hooks_path_in_each_product_clone_of_the_clone_step(self):
        # The clone step makes the implementer's product clone; the orchestrator holds
        # the seed clone. Both must read the product's tracked hooks directory, so the
        # step sets core.hooksPath in each of them when that directory exists, and
        # does so before it reports the step as done.
        self.made()
        text = (self.srv / "blocks/demo/new.sh").read_text(encoding="utf-8")
        step = text.split('echo "step 5: clones"', 1)[1].split('echo "step 5 ok"', 1)[0]
        self.assertIn('hp="[ ! -d ~/$p/hooks ] || '
                      'git -C ~/$p config core.hooksPath hooks"', step)
        self.assertIn('for a in "$ORCH" "${IMPLS[@]}"; do\n  on "$a" "$hp"\ndone\n', step)
        self.assertLess(step.index("$c github-$P:$GH/$P ~/$p"), step.index('on "$a" "$hp"'))

    def test_block_settings_step_writes_jig_status_line_and_no_other_hook(self):
        # The orchestrator has no settings yet; the spec writer holds only the hooks
        # that jig new-account wrote; the implementer has a status line of another
        # command and a hook of its own. After the step every account's statusLine
        # runs jig's status line, no hook is added, the existing ones are left as
        # they were, and the readback prints each account's command.
        self.made()
        (self.fake / "accounts" / ORCH).mkdir()
        (self.home / ".tmux.conf").write_text("set -g mouse on\n", encoding="utf-8")
        hooks = {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}
        existing = self.account("implementer") / ".claude/settings.json"
        existing.parent.mkdir(exist_ok=True)
        existing.write_text(json.dumps({"statusLine": {"type": "command",
                                                       "command": "/usr/bin/other-line"},
                                        "hooks": hooks}), encoding="utf-8")
        result = self.run_settings_step()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("settings made"), 3, result.stdout)
        for account in (ORCH, "specwriter", "implementer"):
            settings = self.settings(account)
            self.assertEqual(settings["statusLine"],
                             {"type": "command", "command": JIG_STATUS_LINE,
                              "refreshInterval": 60})
            self.assertIn(f"{account} statusLine {JIG_STATUS_LINE}\n", result.stdout)
        self.assertNotIn("hooks", self.settings(ORCH))
        self.assertEqual(self.settings("specwriter")["hooks"],
                         jig_unit_state.with_hooks({})["hooks"])
        self.assertEqual(self.settings("implementer")["hooks"], hooks)
        self.assertTrue((existing.parent / "settings.json.bak-new").is_file())
        again = self.run_settings_step()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(again.stdout.count("settings kept"), 3, again.stdout)

    def test_block_sets_jig_status_line_and_names_no_other_tool(self):
        # The block names jig's status line as the command, reads it back per
        # account, and says that jig new did not check it; nothing in it names the
        # session-log hooks or the host tool of the old status line.
        self.made()
        text = (self.srv / "blocks/demo/new.sh").read_text(encoding="utf-8")
        self.assertIn(f"LINE={JIG_STATUS_LINE}\n", text)
        self.assertIn('echo "$a statusLine $c"', text)
        readback_note = text[text.index("# Readback. Expected:"):text.index("--- readback")]
        self.assertIn("statusLine", readback_note)
        header = text[text.index("Checked by jig new:"):text.index("set -eu")]
        checked, not_checked = header.split("Not checked:")
        self.assertNotIn("status line", checked)
        self.assertIn("status line", not_checked)
        for word in ("session-log", "merge-hooks", "hooks.json", "SESSION_LOG",
                     "STATUSLINE", "statusline.py"):
            self.assertNotIn(word, text)

    def test_refuses_when_not_run_as_the_orchestrator(self):
        result = self.new(PROJECT, USER="someone", LOGNAME="someone")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"run as {ORCH}", result.stderr)
        self.assertFalse((self.srv / "blocks" / PROJECT).exists())

    def test_refuses_without_the_host_facts(self):
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST)
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1)
        self.assertIn("sets no GITHUB_OWNER", result.stderr)
        self.assertIn("GITHUB_OWNER  the GitHub account", result.stderr)
        self.assertFalse((self.srv / "blocks" / PROJECT).exists())

    def test_refuses_without_host_conf_and_names_every_key(self):
        (self.srv / "host.conf").unlink()
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot read", result.stderr)
        for key in ("OWNER", "HOST", "GITHUB_OWNER", "MODEL_POLICY  the model policy",
                    "ORCH_ACCOUNT=orchestrator", "SPEC_ACCOUNT=", "IMPL_ACCOUNT="):
            self.assertIn(f"  {key}", result.stderr)
        # The keys of the old status line and the session-log hooks are gone, and no
        # key has a host path as its default.
        for key in ("SESSION_LOG", "STATUSLINE"):
            self.assertNotIn(key, result.stderr)
        optional = result.stderr.split("Optional", 1)[1].splitlines()[1:]
        self.assertEqual(len(optional), 3, result.stderr)
        for line in optional:
            self.assertNotIn("/", line)
        readme = (ROOT / "templates" / "new" / "README.md").read_text(encoding="utf-8")
        for key in ("OWNER", "HOST", "GITHUB_OWNER", "ORCH_ACCOUNT", "SPEC_ACCOUNT",
                    "IMPL_ACCOUNT", "MODEL_POLICY"):
            self.assertIn(f"| `{key}` |", readme)
        for key in ("SESSION_LOG", "STATUSLINE"):
            self.assertNotIn(f"`{key}`", readme)
        self.assertIn("| `MODEL_POLICY` | yes |", readme)
        self.assertFalse((self.srv / "blocks" / PROJECT).exists())

    def test_refuses_without_the_model_policy_and_names_the_key(self):
        # The policy file has no default: a host.conf without it is refused before
        # anything is made.
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST, GITHUB_OWNER=GITHUB)
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1)
        self.assertIn("sets no MODEL_POLICY", result.stderr)
        self.assertFalse((self.srv / "blocks" / PROJECT).exists())

    def test_refuses_when_the_model_policy_is_not_a_file(self):
        # The key is there but names nothing; the refusal names the key.
        self.policy.unlink()
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"MODEL_POLICY: {self.policy} is not a file", result.stderr)
        self.assertFalse((self.srv / "blocks" / PROJECT).exists())

    def test_unreachable_account_refuses_and_a_rerun_completes(self):
        (self.fake / "ssh-fails").write_text("", encoding="utf-8")
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1)
        self.assertIn("account specwriter", result.stderr)
        self.assertFalse((self.srv / "blocks/demo/new.sh").exists())
        (self.fake / "ssh-fails").unlink()
        self.made()
        self.assertTrue((self.srv / "blocks/demo/new.sh").exists())

    def test_usage_error(self):
        self.assertEqual(self.new().returncode, 2)
        self.assertEqual(self.new("a", "b").returncode, 2)


class JigNewKeyTypeTest(JigNewCase):
    """The type of the deploy keys that jig new makes, from KEY_TYPE of host.conf."""

    def with_host_keys(self, **keys):
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST, GITHUB_OWNER=GITHUB,
                       MODEL_POLICY=self.policy, **keys)

    def keygen_calls(self):
        return ssh_support.calls(self.ssh_fixture, "ssh-keygen")

    def assert_refused_with_nothing_made(self, words):
        before = self.snapshot()
        result = self.new(PROJECT)
        self.assert_one_line_failure(result, words)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.keygen_calls(), [])

    def test_without_a_key_type_every_deploy_key_is_ed25519(self):
        # A host.conf with no KEY_TYPE keeps the one type jig made before the key
        # existed: each of the five deploy keys is made with the words of ed25519.
        self.made()
        calls = self.keygen_calls()
        self.assertEqual(len(calls), 5, calls)
        for call in calls:
            self.assertTrue(call.startswith("-q -N  -t ed25519 -C "), call)

    def test_each_type_that_github_documents_gives_its_words_of_ssh_keygen(self):
        # Each value of KEY_TYPE that a deploy key may have reaches every account part,
        # which makes each key with the words of that type and no other.
        expected = {"ed25519": "-t ed25519", "ecdsa-p256": "-t ecdsa -b 256",
                    "ecdsa-p384": "-t ecdsa -b 384", "ecdsa-p521": "-t ecdsa -b 521",
                    "rsa-3072": "-t rsa -b 3072", "rsa-4096": "-t rsa -b 4096"}
        for number, (value, words) in enumerate(expected.items(), 1):
            with self.subTest(value):
                (self.ssh_fixture / "ssh-keygen-calls").unlink(missing_ok=True)
                self.with_host_keys(KEY_TYPE=value)
                result = self.new(f"keys{number}")
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = self.keygen_calls()
                self.assertEqual(len(calls), 5, calls)
                for call in calls:
                    self.assertTrue(call.startswith(f"-q -N  {words} -C "), call)

    def test_a_value_outside_the_table_is_refused_before_any_file(self):
        # dsa is no type of jig, and GitHub no longer takes DSA keys: the refusal names
        # the value, and jig new writes no file and makes no key.
        self.with_host_keys(KEY_TYPE="dsa")
        self.assert_refused_with_nothing_made("jig new: KEY_TYPE=dsa: not a key type of jig")

    def test_a_type_that_ssh_on_the_host_does_not_list_is_refused(self):
        # The fixture's ssh lists no P-521 key, so the value of that curve is refused
        # with the name that ssh -Q key lacks, before any file.
        ssh_support.set_lists(self.ssh_fixture, keys=[
            name for name in ssh_support.HOST_KEYS if name != "ecdsa-sha2-nistp521"])
        self.with_host_keys(KEY_TYPE="ecdsa-p521")
        self.assert_refused_with_nothing_made(
            "KEY_TYPE=ecdsa-p521: ssh -Q key on this host does not list ecdsa-sha2-nistp521")

    def test_a_hybrid_type_is_refused_for_a_deploy_key_even_when_ssh_lists_it(self):
        # ssh on the fixture host can make an ML-DSA hybrid key, but GitHub documents
        # no such deploy key, so jig new refuses it.
        ssh_support.set_lists(self.ssh_fixture,
                              keys=[*ssh_support.HOST_KEYS, "ssh-mldsa44-ed25519"])
        self.with_host_keys(KEY_TYPE="mldsa44-ed25519")
        self.assert_refused_with_nothing_made(
            "KEY_TYPE=mldsa44-ed25519: GitHub documents no deploy key of this type")

    def test_a_refusal_of_ssh_keygen_stops_before_the_host_entry(self):
        # ssh -Q key lists the type but ssh-keygen refuses its words: the run exits 1
        # with the line of ssh-keygen, the orchestrator's ~/.ssh/config gets no Host
        # entry for a key that is not there, and no block is written.
        (self.ssh_fixture / "keygen-refuses").write_text("rsa", encoding="utf-8")
        self.with_host_keys(KEY_TYPE="rsa-4096")
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("ssh-keygen -t rsa -b 4096: unknown key type rsa", result.stderr)
        self.assertFalse((self.home / ".ssh" / "config").exists())
        self.assertFalse((self.srv / "blocks" / PROJECT / "new.sh").exists())

    def test_account_part_has_the_words_of_the_module_for_each_type(self):
        # jig new sends the account part alone, so it holds its own copy of the words
        # of ssh-keygen; the copy must give each type the words of lib/jig_ssh.py.
        namespace = {"__name__": "jig_new_account"}
        text = (ROOT / "libexec" / "jig-new-account").read_text(encoding="utf-8")
        exec(compile(text, "jig-new-account", "exec"), namespace)
        self.assertEqual(namespace["KEYGEN_WORDS"],
                         {value: words for value, (_, words, _) in jig_ssh.KEY_TYPES.items()})

    def test_account_part_refuses_a_type_outside_its_table(self):
        # The account part can also be run by hand; a value it has no words for stops
        # it with the line that names the value, before any directory is made.
        env = self.env(PATH=f"{self.bin_dir}:{os.environ['PATH']}")
        tool = ROOT / "libexec" / "jig-new-account"
        result = run([sys.executable, tool, "--key-type=dsa", f"--kex={ssh_support.HYBRID}",
                      PROJECT, "orch", ORCH, "conf", "demo-dev"], env=env)
        self.assert_one_line_failure(result, "KEY_TYPE=dsa: not a key type of jig")
        self.assertFalse((self.home / "ws").exists())
        # Without both words before the project, the run is a usage error.
        for words in ([PROJECT, "orch", ORCH, "conf"],
                      ["--key-type=ed25519", PROJECT, "orch", ORCH, "conf"]):
            self.assertEqual(run([sys.executable, tool, *words], env=env).returncode, 2)


# Stands in for ssh in the cut readback of a block. It names as the key exchange the
# first name of KexAlgorithms, on stderr as ssh -v does, and none for the account in
# NO_KEX; a call with -T exits 1, as ssh -T to GitHub does. on() runs its command here.
READBACK_SSH = """ssh() {
  local k= w
  for w in "$@"; do
    case $w in KexAlgorithms=*) k=${w#KexAlgorithms=}; k=${k%%,*} ;; esac
  done
  echo "$*" >> "$SSH_LOG"
  case " $* " in
    *" $NO_KEX@localhost "*) ;;
    *" -v "*) echo "debug1: kex: algorithm: $k" >&2 ;;
  esac
  case " $* " in *" -T "*) return 1 ;; esac
}
on() { eval "$2"; }
"""


class JigNewKexTest(JigNewCase):
    """The key exchanges of JIG_KEX in the Host entries and the blocks of jig new."""

    def with_host_keys(self, **keys):
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST, GITHUB_OWNER=GITHUB,
                       MODEL_POLICY=self.policy, **keys)

    def kex_lines(self, home):
        text = (home / ".ssh" / "config").read_text(encoding="utf-8")
        return [line for line in text.splitlines() if "KexAlgorithms" in line]

    def assert_host_entries(self, kex):
        """Each Host entry of each account offers GitHub the list kex and no other."""
        homes = {self.home: 2, self.account("specwriter"): 1, self.account("implementer"): 2}
        for home, entries in homes.items():
            self.assertEqual(self.kex_lines(home), [f"  KexAlgorithms {kex}"] * entries,
                             home)

    def test_each_host_entry_offers_the_hybrid_ones_of_the_host(self):
        self.made()
        self.assert_host_entries(ssh_support.HYBRID)

    def test_a_host_without_ml_kem_gets_the_two_other_names(self):
        ssh_support.set_lists(self.ssh_fixture, kex=[
            name for name in ssh_support.HOST_KEX if name != "mlkem768x25519-sha256"])
        self.made()
        self.assert_host_entries("sntrup761x25519-sha512,sntrup761x25519-sha512@openssh.com")

    def test_a_host_with_no_hybrid_one_is_refused_before_any_file(self):
        ssh_support.set_lists(self.ssh_fixture, kex=["curve25519-sha256", "ecdh-sha2-nistp256"])
        before = self.snapshot()
        result = self.new(PROJECT)
        self.assert_one_line_failure(
            result, "jig new: JIG_KEX: no post-quantum hybrid key exchange on this host")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(ssh_support.calls(self.ssh_fixture, "ssh-keygen"), [])

    def test_a_name_that_ssh_does_not_list_is_refused_before_any_file(self):
        self.with_host_keys(JIG_KEX="nokex")
        before = self.snapshot()
        result = self.new(PROJECT)
        self.assert_one_line_failure(
            result, "jig new: JIG_KEX: ssh -Q kex on this host does not list nokex")
        self.assertEqual(self.snapshot(), before)

    def test_a_classical_name_is_taken_with_a_warning_line(self):
        # The owner may let the connections fall back by naming a classical key
        # exchange; jig new takes it, says so once, and exits 0.
        self.with_host_keys(JIG_KEX="curve25519-sha256")
        result = self.made()
        self.assertIn("JIG_KEX: curve25519-sha256 is not a post-quantum hybrid key exchange",
                      result.stderr.splitlines())
        self.assertEqual(result.stderr.count("JIG_KEX:"), 1, result.stderr)
        self.assert_host_entries("curve25519-sha256")

    def blocks(self):
        """Make a project of each form; return the text of each block by its form."""
        texts = {}
        for form, project, words in (("new", "kexa", []), ("existing", "kexb", ["--existing"])):
            result = self.new(project, *words)
            self.assertEqual(result.returncode, 0, result.stderr)
            texts[form] = (project, (self.srv / "blocks" / project / "new.sh")
                           .read_text(encoding="utf-8"))
        return texts

    def test_each_block_sets_the_list_on_every_ssh(self):
        # GIT_SSH_COMMAND, on() and every other ssh line offer the list of KEX, which
        # the block sets as a fact, one name a line, and to the list of the host.
        for form, (_, text) in self.blocks().items():
            with self.subTest(form):
                self.assertIn('export GIT_SSH_COMMAND="ssh -o BatchMode=yes '
                              '-o KexAlgorithms=$KEX"\n', text)
                on = text[text.index("on() {"):]
                on = on[:on.index("\n}\n")]
                self.assertIn('ssh -o BatchMode=yes -o KexAlgorithms="$KEX" "$1@localhost"', on)
                # The code of the block without its comments, whole-line or trailing.
                code = [line.split(" # ", 1)[0] for line in text.splitlines()
                        if not line.lstrip().startswith("#")]
                ssh_lines = [line for line in code if re.search(r"\b(ssh|scp) -", line)]
                self.assertGreater(len(ssh_lines), 6, form)
                for line in ssh_lines:
                    self.assertIn("KexAlgorithms", line)
                facts = [line for line in code if line.startswith("KEX=")]
                self.assertEqual(facts, ["KEX=mlkem768x25519-sha256",
                                         "KEX=$KEX,sntrup761x25519-sha512",
                                         "KEX=$KEX,sntrup761x25519-sha512@openssh.com"])
                value = run(["bash", "-c", "\n".join(facts) + '\necho "$KEX"'],
                            env=self.env())
                self.assertEqual(value.stdout, ssh_support.HYBRID + "\n")

    def test_each_readback_names_the_key_exchange_of_each_destination(self):
        # The readback has one kex line for each account and for each GitHub alias as
        # each account that uses it, with the name that ssh -v reports for a
        # connection with the options of the block, and none for an account where
        # ssh reports no key exchange. ssh -T to GitHub exits 1 and the readback goes
        # on.
        first = "mlkem768x25519-sha256"
        for form, (project, text) in self.blocks().items():
            with self.subTest(form):
                part = text[text.index("kex() {"):text.index('echo "new done"')]
                prelude = (f"set -eu -o pipefail\nP={project}\nORCH={ORCH}\n"
                           f"SPEC=specwriter\nIMPLS=(implementer)\nKEX={ssh_support.HYBRID}\n")
                log = self.tmp / f"ssh-log-{form}"
                result = run(["bash", "-c", prelude + READBACK_SSH + part + "echo end\n"],
                             env=self.env(SSH_LOG=str(log), NO_KEX="specwriter"))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), [
                    f"kex {ORCH}@localhost: {first}",
                    "kex specwriter@localhost: none",
                    f"kex implementer@localhost: {first}",
                    f"kex github-{project}-dev as {ORCH}: {first}",
                    f"kex github-{project} as {ORCH}: {first}",
                    f"kex github-{project}-dev as specwriter: {first}",
                    f"kex github-{project}-dev as implementer: {first}",
                    f"kex github-{project} as implementer: {first}",
                    "end"])
                calls = log.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(calls), 8)
                for call in calls:
                    self.assertIn("-v ", call)
                    self.assertIn(f"-o KexAlgorithms={ssh_support.HYBRID} ", call)
                comment = text[text.index("# Readback."):text.index('echo "--- readback')]
                sentence = " ".join(line.lstrip("# ") for line in comment.splitlines())
                self.assertIn("one line kex for each account and for each GitHub alias",
                              sentence)
                self.assertIn("each with a name of the list KEX", sentence)


class JigNewTrustTest(TrustStepMixin, JigNewCase):
    """The trust mark of the -dev clone: jig new marks its own account, the block the rest."""

    def test_new_marks_the_orchestrators_dev_clone_and_says_so_in_every_run(self):
        # The first run makes the mark; a second run, which writes no block, finds it
        # there, writes nothing and still prints its line.
        first = self.made()
        self.assertEqual(self.trust_lines(first.stdout), [f"trust {ORCH}: trusted"])
        self.assertEqual(self.trust_entry(self.home), {"hasTrustDialogAccepted": True})
        state = self.home / ".claude.json"
        self.assertEqual(state.stat().st_mode & 0o777, 0o600)
        before = state.stat()
        second = self.new(PROJECT)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("kept ", second.stdout)
        self.assertEqual(self.trust_lines(second.stdout), [f"trust {ORCH}: kept"])
        self.assertEqual((state.stat().st_ino, state.stat().st_mtime_ns),
                         (before.st_ino, before.st_mtime_ns))

    def test_new_sets_a_mark_that_a_stopped_first_run_did_not_set(self):
        # A first run that stopped after it made the clone left no mark.
        self.made()
        (self.home / ".claude.json").unlink()
        second = self.new(PROJECT)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.trust_lines(second.stdout), [f"trust {ORCH}: trusted"])
        self.assertEqual(self.trust_entry(self.home), {"hasTrustDialogAccepted": True})

    def test_new_names_a_file_it_cannot_use_and_still_exits_0(self):
        state = self.home / ".claude.json"
        state.write_text("{not json", encoding="utf-8")
        result = self.made()
        lines = result.stdout.splitlines()
        at = lines.index(f"trust {ORCH}: not marked")
        self.assertIn(f"{state} of {ORCH}: it is not JSON", lines[at - 1])
        self.assertEqual(state.read_text(encoding="utf-8"), "{not json")

    def test_block_marks_the_dev_clone_of_the_spec_writer_and_the_implementer(self):
        self.made()
        for value in ("trusted", "kept"):
            result = self.run_trust_step()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.splitlines(),
                             [f"trust specwriter: {value}", f"trust implementer: {value}"])
        for account in ("specwriter", "implementer"):
            home = self.account(account)
            self.assertEqual(self.trust_entry(home), {"hasTrustDialogAccepted": True})
            self.assertEqual((home / ".claude.json").stat().st_mode & 0o777, 0o600)

    def test_block_goes_on_past_an_account_it_cannot_mark(self):
        # The implementer cannot be reached and the spec writer's file is not JSON:
        # each gets its line and "not marked", and the step ends with exit 0.
        self.made()
        shutil.rmtree(self.account("implementer"))
        state = self.account("specwriter") / ".claude.json"
        state.write_text("[]", encoding="utf-8")
        result = self.run_trust_step()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertIn(f"{state} of specwriter: its top level is not an object", lines[0])
        self.assertEqual(lines[1:], ["trust specwriter: not marked", "new: no ssh to implementer",
                                     "trust implementer: not marked"])
        self.assertEqual(state.read_text(encoding="utf-8"), "[]")


# Stand-ins for the commands of a block, so that a whole block runs on no account and
# no GitHub. Each call to an account prints its words; gh finds every repo and no
# deploy key; git prints its words, which reads as a remote that has its heads
# already; place, of the --existing form, finds every product place empty.
BLOCK_STUBS = f"""
id() {{ echo {OWNER}; }}
on() {{ echo "on $1: $2"; }}
ssh() {{ echo "ssh $*"; cat > /dev/null; }}
gh() {{
  case "$1 $2" in
    "auth status" | "repo view" | "deploy-key list") return 0 ;;
  esac
  echo "gh $*"
}}
git() {{ echo "git $*"; }}
place() {{ echo absent; }}
"""

# The path at which a block runs push-on-token.sh: the script of jig's newest install.
INSTALLED_PUSH = "/opt/jig/current/tools/push-on-token.sh"
# A token of plain test text. A test greps every output of the copy for it.
FIXTURE_TOKEN = "fixture-token-text-0451"
# Runs a command of a block in the fixture home of its account. The ssh options are
# dropped, and stdin goes through to the command, as the copy of the token needs.
HOME_SSH = ('ssh() {\n  while [ "$1" = -o ]; do shift 2; done\n'
            '  local home="$FAKE/accounts/${1%@*}"\n'
            '  shift\n  (cd "$home" && HOME="$home" bash -c "$*")\n}\n')


def run_token_step(case, text, step):
    """Run the token step of a block and the token lines of its readback.

    The step runs in the fixture homes under FAKE, with the push-on-token.sh of this
    tree in place of the installed one, so no real account, file or clone is touched.
    The block's own path of the script is checked first, as the test replaces it.
    """
    case.assertIn(f"PUSH={INSTALLED_PUSH}\n", text)
    text = text.replace(f"PUSH={INSTALLED_PUSH}\n",
                        f"PUSH={ROOT / 'tools' / 'push-on-token.sh'}\n")
    header = text[text.index("set -eu"):text.index('echo "step 1:')]
    body = text[text.index(f'echo "step {step}: token"'):text.index("# Readback.")]
    readback = text[text.index("# Only whether"):text.index("# The key exchange")]
    # The block of jig new sets the product clone's path in its clone step, which
    # does not run here.
    script = header + HOME_SSH + "p=ws/src/$P\n" + body + readback
    return run(["bash", "-c", script],
               env=case.env(FAKE=str(case.fake), TMPDIR=str(case.tmp)))


def token_fixture(case, first, project, mode=0o600, text=FIXTURE_TOKEN):
    """Give the first account a token file of the project with the given mode."""
    path = case.account(first) / ".config/jig" / f"{project}-token"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def assert_no_token_text(case, result):
    """Neither output of a run holds any of the token's text."""
    for name, output in (("stdout", result.stdout), ("stderr", result.stderr)):
        case.assertNotIn(FIXTURE_TOKEN, output, name)
        case.assertNotIn("fixture-token", output, name)


class JigNewImplAccountsTest(JigNewCase):
    """IMPL_ACCOUNT of host.conf as a list: each implementer account gets its part."""

    ACCOUNTS = ("ia", "ib")

    def setUp(self):
        super().setUp()
        for account in self.ACCOUNTS:
            self.account(account).mkdir()

    def with_accounts(self, value):
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST, GITHUB_OWNER=GITHUB,
                       MODEL_POLICY=self.policy, IMPL_ACCOUNT=value)

    def conf(self, home, project="p1"):
        text = (home / ".config/jig" / f"{project}.conf").read_text(encoding="utf-8")
        return dict(line.split("=", 1) for line in text.splitlines()
                    if "=" in line and not line.startswith("#"))

    def run_whole_block(self, project):
        """Run the whole block of a project with BLOCK_STUBS; return its output."""
        (self.home / ".tmux.conf").write_text("set -g mouse on\n", encoding="utf-8")
        text = (self.srv / "blocks" / project / "new.sh").read_text(encoding="utf-8")
        header = text[text.index("set -eu"):text.index('echo "step 1:')]
        body = text[text.index('echo "step 1:'):]
        result = run(["bash", "-c", header + BLOCK_STUBS + body],
                     env=self.env(TMPDIR=str(self.tmp)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def assert_steps_of_each_account(self, out, project, existing):
        """Each implementer account has its line in each step and in the readback."""
        homes = {account: self.account(account) for account in self.ACCOUNTS}
        policy = self.policy.read_text(encoding="utf-8")
        dev, product = f"ws/src/{project}-dev", f"ws/src/{project}"
        lines = out.splitlines()
        for account, home in homes.items():
            with self.subTest(account=account):
                wanted = [f"on {account}: true",
                          f"key {account} {project}-dev made", f"key {account} {project} made",
                          f"on {account}: [ -d ~/{dev} ] || git clone -q -b 0.1 "
                          f"github-{project}-dev:{GITHUB}/{project}-dev ~/{dev}",
                          f"rule {account} made", f"tmux {account} made",
                          f"kex {account}@localhost: none",
                          f"kex github-{project}-dev as {account}: none",
                          f"kex github-{project} as {account}: none"]
                if existing:
                    wanted += [f"{account} product place: absent",
                               f"on {account}: git clone -q github-{project}:{GITHUB}/"
                               f"{project} ~/{product}"]
                else:
                    wanted += [f"on {account}: [ -d ~/{product} ] || git clone -q -b 0.1 "
                               f"github-{project}:{GITHUB}/{project} ~/{product}",
                               f"on {account}: [ ! -d ~/{product}/hooks ] || "
                               f"git -C ~/{product} config core.hooksPath hooks"]
                for line in wanted:
                    self.assertIn(line, lines)
                self.assertIn(f"{account}@localhost python3 -I - {account} $HOME/{dev}", out)
                self.assertIn(f"{account}@localhost python3 -I - {JIG_STATUS_LINE}", out)
                for word in ("statusLine", "head", "tmux") + (("product",) if existing else ()):
                    self.assertTrue(any(line.startswith(f"{account} {word} ") for line in lines),
                                    word)
                self.assertIn(f'user = "{account}"\ncwd = "{home}/{dev}"\n'
                              'role = "implementer"\n', policy)
        self.assertIn("rules=4", lines)
        for first, second in (("on ia: true", "on ib: true"),
                              ("kex ia@localhost: none", "kex ib@localhost: none")):
            self.assertLess(lines.index(first), lines.index(second))

    def test_each_implementer_account_gets_its_part_in_the_order_of_the_list(self):
        # With two implementer accounts, jig new runs the account part in ia and then in
        # ib. Every conf file holds the whole list, the spec writer first in
        # REV_ACCOUNT. The block, run with stand-ins for ssh and GitHub, does the steps
        # of an implementer in each account. The checks of the seed name the first
        # account, which can run them, and state.md has a login line for each.
        self.with_accounts("ia ib")
        self.assertEqual(self.new("p1").returncode, 0)
        targets = (self.fake / "ssh-targets").read_text(encoding="utf-8").split()
        self.assertEqual(targets, ["specwriter@localhost", "ia@localhost", "ib@localhost"])
        for home in (self.home, self.account("specwriter"), *map(self.account, self.ACCOUNTS)):
            conf = self.conf(home)
            self.assertEqual(conf["IMPL_ACCOUNT"], "ia ib", home)
            self.assertEqual(conf["REV_ACCOUNT"], "specwriter ia ib", home)
        for account in self.ACCOUNTS:
            self.assertTrue((self.account(account) / ".ssh/p1_dev_deploy").exists())
            self.assertTrue((self.account(account) / ".ssh/p1_deploy").exists())
        dev = self.home / "ws/src/p1-dev"
        rows = (dev / "checks.tsv").read_text(encoding="utf-8").splitlines()[1:]
        self.assertTrue(rows)
        self.assertEqual({row.split("\t")[2] for row in rows}, {"ia"})
        state = (dev / "impl/orch/state.md").read_text(encoding="utf-8")
        self.assertIn("- The claude.ai login of ia: expires not known, no date.\n"
                      "- The claude.ai login of ib: expires not known, no date.\n", state)
        self.assertEqual(state.count("The claude.ai login of i"), 2)
        # The homes are too long for one line of the block, and bash still reads both.
        block = self.srv / "blocks/p1/new.sh"
        text = block.read_text(encoding="utf-8")
        self.assertEqual([line for line in text.splitlines() if len(line) >= 75], [])
        header = text[text.index("set -eu"):text.index('echo "step 1:')]
        listed = run(["bash", "-c", header + 'printf "%s\\n" "${IMPLS[@]}" "${IMPL_HOMES[@]}"'],
                     env=self.env(TMPDIR=str(self.tmp)))
        self.assertEqual(listed.stdout.splitlines(),
                         ["ia", "ib", *(str(self.account(name)) for name in self.ACCOUNTS)])
        self.assert_steps_of_each_account(self.run_whole_block("p1"), "p1", existing=False)

    def test_existing_form_checks_and_clones_the_product_in_each_implementer_account(self):
        # The same with --existing: step 1 looks at the product place of ia and of ib,
        # and the clone step clones the product in each of them.
        self.with_accounts("ia ib")
        result = self.new("p1", "--existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        for account in self.ACCOUNTS:
            self.assertEqual(self.conf(self.account(account))["IMPL_ACCOUNT"], "ia ib")
        self.assert_steps_of_each_account(self.run_whole_block("p1"), "p1", existing=True)

    def test_block_of_each_form_copies_the_token_to_each_account_after_the_first(self):
        # With ia and ib, the block of either form, run with stand-ins, looks for the
        # token file in ia, sends it to ib only, points the pushes of ib's product
        # clone at ib's copy, and reads back one token line, for ib. The first
        # account, ia, gets no copy, no push URL and no token line.
        self.with_accounts("ia ib")
        for project, form in (("p1", ()), ("p2", ("--existing",))):
            with self.subTest(form=form):
                self.assertEqual(self.new(project, *form).returncode, 0)
                out = self.run_whole_block(project)
                lines = out.splitlines()
                token = f"~/.config/jig/{project}-token"
                for line in ("step 8: token", f"on ia: [ -s {token} ]",
                             "token ib copied from ia",
                             f"on ib: {INSTALLED_PUSH} ~/ws/src/{project} {token}",
                             "token ib: present"):
                    self.assertIn(line, lines)
                self.assertIn(f"ib@localhost f={token}\numask 077\n", out)
                self.assertNotIn("token ia", out)
                self.assertNotIn(f"on ia: {INSTALLED_PUSH}", out)
                self.assertNotIn(f"ia@localhost f={token}", out)
                self.assertLess(lines.index("step 8: token"),
                                lines.index("--- readback new"))
                self.assertLess(lines.index("--- readback new"),
                                lines.index("token ib: present"))

    def test_state_file_names_the_token_file_of_each_implementer_account(self):
        # With ia and ib, the Open line of the push token in state.md names the token
        # file of the project and both accounts, in the order of the list, so that a
        # renewal reaches the copy in each of them.
        self.with_accounts("ia ib")
        self.assertEqual(self.new("p1").returncode, 0)
        state = (self.home / "ws/src/p1-dev/impl/orch/state.md").read_text(encoding="utf-8")
        item = state.split("- The product push token", 1)[1].split("\n- ", 1)[0]
        self.assertIn("`~/.config/jig/p1-token` of each implementer account,\n"
                      "  ia ib; a renewal writes each copy", item)

    def product_clone(self, account, project="p1"):
        """Give the account a product clone whose origin is the alias of its key."""
        path = self.account(account) / "ws/src" / project
        for words in (["init", "-q", path],
                      ["-C", path, "remote", "add", "origin",
                       f"github-{project}:{GITHUB}/{project}"]):
            result = run(["git", *words], env=self.env())
            self.assertEqual(result.returncode, 0, result.stderr)
        return path

    def test_token_step_of_each_form_copies_text_and_mode_and_never_prints_it(self):
        # The token step of each block form runs over an ssh that works in the fixture
        # homes. ia holds a token file, first of mode 600 and then of mode 640, and ib
        # an old copy. Each run leaves ib with the text and the mode of ia's file, in
        # place of the old copy, sets the push URL of ib's product clone to the https
        # URL of the product, and reads back "token ib: present". No output of the
        # run holds any of the token's text.
        self.with_accounts("ia ib")
        for project, form in (("p1", ()), ("p2", ("--existing",))):
            with self.subTest(form=form):
                self.assertEqual(self.new(project, *form).returncode, 0)
                clone = self.product_clone("ib", project)
                copy = self.account("ib") / ".config/jig" / f"{project}-token"
                copy.write_text("old-copy\n", encoding="utf-8")
                text = (self.srv / "blocks" / project / "new.sh").read_text(encoding="utf-8")
                for mode in (0o600, 0o640):
                    token_fixture(self, "ia", project, mode)
                    result = run_token_step(self, text, 8)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(copy.read_text(encoding="utf-8"), FIXTURE_TOKEN)
                    self.assertEqual(stat.S_IMODE(copy.stat().st_mode), mode)
                    self.assertFalse(copy.with_name(f"{project}-token.new").exists())
                    assert_no_token_text(self, result)
                    self.assertIn("token ib: present", result.stdout.splitlines())
                pushurl = run(["git", "-C", clone, "config", "--get",
                               "remote.origin.pushurl"], env=self.env())
                self.assertEqual(pushurl.stdout.strip(),
                                 f"https://github.com/{GITHUB}/{project}.git")

    def test_without_the_key_the_one_implementer_account_is_implementer(self):
        # A host.conf with no IMPL_ACCOUNT gives the conf files of before: one
        # implementer account, named implementer.
        self.assertEqual(self.new("p1").returncode, 0)
        conf = self.conf(self.home)
        self.assertEqual(conf["IMPL_ACCOUNT"], "implementer")
        self.assertEqual(conf["REV_ACCOUNT"], "specwriter implementer")
        text = (self.srv / "blocks/p1/new.sh").read_text(encoding="utf-8")
        self.assertIn("IMPLS=(implementer)\n", text)

    def test_a_list_that_repeats_an_account_or_names_the_spec_writer_is_refused(self):
        # An account named twice, and the spec writer named as an implementer, are each
        # refused with a line that names the account, and no file is written anywhere.
        for value, account in (("ia ia", "ia"), ("specwriter ib", "specwriter"),
                               (f"ia {ORCH}", ORCH), ("ia I/b", "I/b")):
            with self.subTest(value):
                self.with_accounts(value)
                before = self.snapshot()
                result = self.new("p1")
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"IMPL_ACCOUNT", result.stderr)
                self.assertIn(account, result.stderr)
                self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)
                self.assertEqual(self.snapshot(), before)

    def test_a_failure_in_the_second_account_stops_before_the_block(self):
        # ib cannot be reached: jig new stops with a line that names ib, and writes no
        # block, so the owner never runs a block for a half-made project.
        self.with_accounts("ia ib")
        shutil.rmtree(self.account("ib"))
        result = self.new("p1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("account ib", result.stderr)
        self.assertFalse((self.srv / "blocks/p1/new.sh").exists())

    def test_readme_gives_the_list_key_and_the_three_template_names(self):
        text = (ROOT / "templates/new/README.md").read_text(encoding="utf-8")
        self.assertIn("| `IMPL_ACCOUNT` | no | the implementer accounts: one or more account "
                      "names, split by spaces, in order | `implementer` |", text)
        self.assertIn("| `@IMPL@` | the first implementer account |", text)
        self.assertIn("| `@IMPL_ACCOUNTS@` | the implementer accounts, split by spaces, in "
                      "order |", text)
        self.assertIn("| `@IMPL_HOMES@` | the homes of the implementer accounts, in the same "
                      "order |", text)


def prompt_section(text, name, following):
    """The words of one section of a prompt, from its label up to the next label."""
    start = text.index(f"\n{name}:")
    return " ".join(text[start:text.index(f"\n{following}:", start)].split())


class PromptTemplateTest(unittest.TestCase):
    """The prompt template that the orchestrator fills for each unit of a new project."""

    def setUp(self):
        self.text = (ROOT / "templates" / "prompt.md").read_text(encoding="utf-8")

    def test_premise_check_runs_a_full_product_check_with_skip_passed(self):
        # A unit whose premise repeats a full check that passed at the same commit wastes
        # the time of that check; the premise rules say to run it with the skip option,
        # and a check after a product commit of the unit with none.
        premise = prompt_section(self.text, "PREMISE CHECK", "REQUIREMENTS")
        self.assertIn("A full product check here runs jig run-check <project> <name> "
                      "--skip-passed, so that a unit after a pass at the same commit skips "
                      "it; a check of a later step, after a product commit of the unit, "
                      "runs with no option.", premise)

    def test_session_economy_says_to_edit_files_with_the_edit_tool(self):
        # A long shell command that writes files can bring up a safety dialog, and a
        # dialog stops an unattended session; every prompt says so in its economy rules.
        economy = prompt_section(self.text, "SESSION ECONOMY", "STEPS")
        self.assertIn("Edit files with the edit tool, never with a shell heredoc or with a "
                      "script that writes files.", economy)

    def test_session_economy_says_to_push_before_a_stop_and_how_to_restart(self):
        # A unit that keeps a -dev commit local across a stop leaves work that only a
        # restart of the same ID can keep, and a restart that reads everything again
        # spends its context; the economy rules give both rules.
        economy = prompt_section(self.text, "SESSION ECONOMY", "STEPS")
        self.assertIn("Push each -dev commit before you stop; never keep -dev commits local "
                      "across a stop.", economy)
        self.assertIn("On a restart, read the progress file first, go to the first step not "
                      "done, and read only the files that this step and the steps after it "
                      "need.", economy)

    def test_steps_send_a_refused_push_and_an_unpushed_report_to_the_unit_rules(self):
        # The unit rules of CLAUDE.md, which every unit loads, give the rounds of a
        # refused push and where a report goes that cannot be pushed. The STEPS line
        # names that section instead of saying the two rules a second time.
        steps = prompt_section(self.text, "STEPS", "ESCALATION")
        self.assertEqual(steps, "STEPS: 1 premise; 2 ...; n-1 commit, push; n report, committed "
                         "alone as \"log: <ID>\", pushed. A refused push, and a report that "
                         "cannot be pushed: CLAUDE.md, Unit rules.")
        for old in ("up to 3 rounds", "fetch, rebase", "~/ws/reviews/<project>/<ID>-report.md",
                    "its last message"):
            self.assertNotIn(old, self.text)
        self.assertNotIn("once", self.text.split("\nSTEPS:", 1)[1])

    def test_role_holds_the_security_defect_rule_for_a_project_with_a_reference(self):
        # The prompt of a project with a reference carries each part of the rule on a
        # known security defect of that reference, in words that fit any project.
        role = prompt_section(self.text, "ROLE", "STATE")
        rule = role.split("<In a project with reference yes: ", 1)[1].split(">", 1)[0]
        for part in ("a known security defect of the reference is named only by its OI-n, "
                     "in CLAUDE.md and in every record, and no record says more about it.",
                     "Work on such a defect is defensive only: the project's own rule, "
                     "written as an approved difference from the reference, with a test.",
                     "Write no tool that is aimed at systems outside the project.",
                     "The disclosure of the defect is Eric's decision.",
                     "When the model refuses a request on it, do not send the same request "
                     "again in other words: make the scope of the work smaller, and report "
                     "NEEDS ERIC with the reason, so that the orchestrator writes a brief "
                     "to Eric.",
                     "The record of such a defect is never deleted."):
            self.assertIn(part, rule)
        # The rule is generic: it names no path of a reference and no record number.
        self.assertNotIn("~/ws/ref", rule)
        self.assertIsNone(re.search(r"OI-[0-9]", rule))


if __name__ == "__main__":
    unittest.main()
