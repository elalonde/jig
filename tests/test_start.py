import contextlib
import grp
import io
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import unittest
from unittest import mock

from tests.support import (BUSY_DELAY, CO_AUTHOR_ADDRESS, LIMIT, ROOT, SHORT_SETTLE, START_SETTLE,
                           TEMPLATE, TempTestCase, hold_clone_lock, load_tool, run, wait_for,
                           write_template_conf)

sys.path.insert(0, str(ROOT / "lib"))

import jig_dirs  # noqa: E402
import record_ids  # noqa: E402
import jig_unit_state  # noqa: E402

JIG = ROOT / "bin" / "jig"
WORKER = ROOT / "libexec" / "jig-start-worker"
START = ROOT / "libexec" / "jig-start"
HOOK = ROOT / "hooks" / "pre-commit"
# jig's commit-msg hook is the pre-commit hook's text with another second line.
MSG_HOOK_TEXT = "".join(["# jig commit-msg hook\n" if number == 1 else line for number, line
                         in enumerate(HOOK.read_text(encoding="utf-8").splitlines(True))])
GOOD_PROMPT = ROOT / "tests" / "fixtures" / "validate" / "good-prompt.md"

SESSION = "jig-impl-demo"
# The supervisor appends to this file of the clone and leaves the commit to the orchestrator.
UPDATES = "impl/orch/updates.log"
DIALOG = ("Quick safety check: Is this a project you created or one you trust?\n"
          " 1. No, exit\n 2. Yes, I trust this folder\n Enter to confirm · Esc to cancel\n")
# The dialog for a folder of --add-dir that Claude Code does not trust, with its folder.
ADDED_DIALOG = (" Adding a new directory:\n {folder}\n This session hasn't worked here "
                "before. Is this a directory you created or one\n you trust?\n"
                " ❯ No, exit\n   Yes, add it\n Enter to confirm · Esc to cancel\n")

# Stands in for claude: says what it was given, then waits as a live session does. With
# claude-dialog-delay in its home, it shows its dialog only after that many seconds.
CLAUDE_DOUBLE = """#!/bin/bash
printf '%s\\0' "$@" > "$HOME/claude-args"
cp "$HOME/.claude.json" "$HOME/claude-json-at-start" 2>/dev/null
printf '%s' "$JIG_UNIT_STATE" > "$HOME/claude-unit-state"
cp "$JIG_UNIT_STATE" "$HOME/state-at-start" 2>/dev/null
pwd > "$HOME/claude-cwd"
echo "double claude output"
[ -f "$HOME/claude-exits" ] && exit 3
[ -f "$HOME/claude-dialog-delay" ] && sleep "$(cat "$HOME/claude-dialog-delay")"
[ -f "$HOME/claude-dialog" ] && cat "$HOME/claude-dialog"
read -r -t 300 answer && echo "$answer" > "$HOME/claude-answered"
"""

# Stands in for ssh: runs the remote command in the worker's home, as the worker.
SSH_DOUBLE = """#!/bin/bash
echo "$1" >> "$WORKER_HOME/ssh-targets"
[ -f "$WORKER_HOME/ssh-fails" ] && exit 255
cd "$WORKER_HOME" || exit 255
HOME=$WORKER_HOME exec bash -c "$2"
"""

# Stands in for sg: says what it was given, then runs the command as the real one does.
SG_DOUBLE = """#!/bin/bash
printf '%s\\0' "$@" >> "$WORKER_HOME/sg-args"
exec /bin/sh -c "$3"
"""

# Runs the worker with another group in its constant: the tests need a group that the
# account running them is, or is not, a member of, and CI has no group jig.
WORKER_WITH_GROUP = """
import importlib.machinery, importlib.util, sys
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("jig_start_worker", sys.argv[1])
spec = importlib.util.spec_from_loader("jig_start_worker", loader)
worker = importlib.util.module_from_spec(spec)
loader.exec_module(worker)
worker.SESSION_GROUP = sys.argv[2]
sys.exit(worker.main(sys.argv[3:]))
"""

# Each line would change if one level of the start command read it as shell.
TRICKY_PROMPT = """Line one has 'single' and "double" quotes, and an ' alone.
A $HOME and ${HOME} and $(touch injected) and `touch injected` stay as they are.
Back\\slash, \\n, 100% of it; a & b | c > d * ? ~ # ! end

After an empty line.
  An indented line.
"""


def load_start():
    """Load jig start, which has no .py name, as a module."""
    return load_tool(START, "jig_start")


class StartCase(TempTestCase):
    """A bare origin, an orchestrator clone and a worker clone, with both homes."""

    def setUp(self):
        super().setUp()
        self.worker_home = self.tmp / "worker"
        self.worker_home.mkdir()
        self.lock_dir = self.tmp / "lock"
        self.lock_dir.mkdir()
        self.tmux_dir = self.tmp / "tmux"
        self.tmux_dir.mkdir()
        self.bin_dir = self.tmp / "bin"
        self.bin_dir.mkdir()
        self.script("claude", CLAUDE_DOUBLE)
        self.ssh = self.script("ssh-double", SSH_DOUBLE)

        self.origin = self.tmp / "origin.git"
        self.ok(["git", "init", "-q", "--bare", "-b", "master", self.origin])
        seed = self.git_init(self.tmp / "seed")
        self.ok(["git", "-C", seed, "remote", "add", "origin", self.origin])
        (seed / ".gitignore").write_text(".claude/settings.local.json\n", encoding="utf-8")
        (seed / "specs").mkdir()
        (seed / "specs" / "spec.md").write_text("the approved spec\n", encoding="utf-8")
        self.git_commit_all(seed)
        self.seed = seed
        self.ok(["git", "-C", seed, "tag", "spec-p0"])
        self.ok(["git", "-C", seed, "push", "-q", "origin", "master", "spec-p0"])

        self.orch_clone = self.clone_to(self.home / "ws" / "src" / "jig-dev")
        self.worker_clone = self.clone_to(self.worker_home / "ws" / "src" / "jig-dev")
        self.write_conf(self.home)
        self.write_conf(self.worker_home)
        # The worker account holds jig's hooks, as jig new-account and jig upgrade
        # leave it, or every start would be refused.
        jig_unit_state.write_hooks(self.settings_path())
        self.prompt = self.home / "ws" / "prompts" / "jig" / "demo.md"
        self.prompt.parent.mkdir(parents=True)
        self.prompt.write_text(GOOD_PROMPT.read_text(encoding="utf-8"), encoding="utf-8")
        self.addCleanup(self.end_tmux)
        self.addCleanup(self.make_writable)

    def base_env(self, **extra):
        # An empty install root makes the dispatcher run this tree, not an installed version.
        env = self.env(JIG_ROOT=str(self.tmp / "no-install"),
                       PATH=f"{self.bin_dir}:{os.environ['PATH']}", JIG_SSH=str(self.ssh),
                       WORKER_HOME=str(self.worker_home), JIG_LOCK_DIR=str(self.lock_dir),
                       TMUX_TMPDIR=str(self.tmux_dir), JIG_START_SETTLE=str(SHORT_SETTLE))
        env.update(extra)
        return env

    def ok(self, command):
        result = run(command, env=self.base_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def clone_to(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.ok(["git", "clone", "-q", "-b", "master", self.origin, path])
        return path

    def write_conf(self, home, **changes):
        write_template_conf(home, "jig", **changes)

    def make_writable(self):
        subprocess.run(["chmod", "-R", "u+w", str(self.tmp)], capture_output=True, check=False)

    def end_tmux(self):
        run(["tmux", "kill-server"], env=self.base_env())

    def tmux(self, *args):
        return run(["tmux", *args], env=self.base_env())

    # A start that passes waits out the whole watch of the new session, so the watch is
    # short unless the test passes settle. A test that expects a refusal while the
    # worker watches passes settle=LIMIT, so that the watch outlasts a slow fixture.
    def start(self, *extra, unit="demo", role="impl", prompt=None, settle=SHORT_SETTLE):
        return run([JIG, "start", "jig", role, unit, prompt or self.prompt, "--expected", "45",
                    *extra], env=self.base_env(JIG_START_SETTLE=str(settle)))

    def worker_alone(self, *extra, unit="demo", role="impl", prompt=None, settle=SHORT_SETTLE):
        return run([WORKER, "jig", role, unit, prompt or self.prompt, "--account", "implementer",
                    "--expected", "45", "--model", "claude-haiku-5-5", *extra],
                   env=self.base_env(HOME=str(self.worker_home),
                                     JIG_START_SETTLE=str(settle)))

    def lock(self):
        return self.lock_dir / "jig-implementer"

    def origin_head(self):
        return self.ok(["git", "-C", self.origin, "rev-parse", "master"])

    def origin_subjects(self):
        return self.ok(["git", "-C", self.origin, "log", "--format=%s", "master"]).splitlines()

    def worker_file(self, name):
        return self.worker_home / name

    def wait_for(self, path, text=None):
        """Wait until the file exists, and holds text when one is given."""
        if not wait_for(lambda: path.exists() and (
                text is None or text in path.read_text(encoding="utf-8"))):
            self.fail(f"{path} never held {text!r}")

    def assert_refused(self, result, name):
        """A refusal names its precondition and leaves every later step undone."""
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"refused: {name}:", result.stderr)
        self.assertEqual(self.origin_subjects(), ["fixture"] * len(self.origin_subjects()))
        self.assertNotEqual(self.tmux("has-session", "-t", f"={SESSION}").returncode, 0)
        self.assertFalse(self.worker_file("claude-args").exists())
        self.assertFalse((self.worker_home / "ws" / "prompts" / "jig" / "demo.md").exists())

    def replace_in_prompt(self, old, new):
        text = self.prompt.read_text(encoding="utf-8")
        self.assertIn(old, text)
        self.prompt.write_text(text.replace(old, new), encoding="utf-8")

    def push_from_seed(self, name="more.md"):
        (self.seed / name).write_text("more\n", encoding="utf-8")
        self.git_commit_all(self.seed)
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", "master"])

    def push_annotated_tag(self, tag):
        """Tag the seed's head with an annotated tag, as jig tag makes them, and push it."""
        self.ok(["git", "-C", self.seed, "tag", "-a", "-m", f"approve {tag}", tag])
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", tag])

    def push_tag(self, tag):
        """Tag the seed's head with a light tag and push it, so that origin has it."""
        self.ok(["git", "-C", self.seed, "tag", tag])
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", tag])

    def assert_tag_form_refused(self, tags, role_text, message):
        """Each tag, put on the ROLE line of the prompt, is refused for its form alone.

        Each tag is on origin, so that only its form can refuse it. role_text replaces
        "Spec tag: spec-p0." of the good prompt, and the refusal holds message; both
        name the tag as {tag}. The check of the prompt's form, which runs first,
        refuses the start.
        """
        original = self.prompt.read_text(encoding="utf-8")
        for tag in tags:
            with self.subTest(tag=tag):
                self.push_tag(tag)
                self.prompt.write_text(original.replace("Spec tag: spec-p0.",
                                                        role_text.format(tag=tag)),
                                       encoding="utf-8")
                result = self.start()
                self.assert_refused(result, "validate")
                self.assertIn(message.format(tag=tag), result.stderr)

    def drop_spec_tag_from_origin(self):
        """Leave origin with no spec tag, as a project has before its first spec is approved.

        The clones keep their local copy, which must not count: origin decides.
        """
        self.ok(["git", "-C", self.origin, "tag", "-d", "spec-p0"])

    def push_kickoff_record(self, tag):
        """Put a kickoff record on origin with no spec tag, approved by an annotated tag."""
        self.drop_spec_tag_from_origin()
        (self.seed / "specs" / "00-kickoff.md").write_text("the kickoff record\n",
                                                           encoding="utf-8")
        self.git_commit_all(self.seed)
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", "master"])
        self.push_annotated_tag(tag)

    def track_update_log(self):
        """Put the orchestrator's update log on origin and in the orchestrator's clone.

        Then append a line to it in that clone, as the supervisor does between commits,
        and return the line. The seed clone stays at origin.
        """
        path = self.seed / UPDATES
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("2026-11-09T09:00:00-08:00 the first hourly update\n", encoding="utf-8")
        self.git_commit_all(self.seed)
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", "master"])
        self.ok(["git", "-C", self.orch_clone, "pull", "-q", "--ff-only", "origin", "master"])
        return self.append_idle_line(self.orch_clone)

    def append_idle_line(self, clone):
        line = f"2026-11-09T10:00:00-08:00 idle: waits for the orchestrator since {clone.name}\n"
        path = clone / UPDATES
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(line)
        return line

    def race_next_push(self):
        """Make the orchestrator's next push lose a race: another commit reaches origin
        first, so the push is refused and the tool must rebase once."""
        hook = self.orch_clone / ".git" / "hooks" / "pre-push"
        hook.write_text(f"""#!/bin/bash
[ -e "{self.tmp}/raced" ] && exit 0
touch "{self.tmp}/raced"
cd "{self.seed}" && unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE
echo raced > raced.md && git add raced.md && git commit -q --no-verify -m raced
git push -q origin master
""", encoding="utf-8")
        hook.chmod(0o755)

    def lose_origin_at_next_push(self):
        """Make origin unreachable from the orchestrator's clone as its next push starts,
        so the push and the fetch after it both fail, as when the network is down."""
        hook = self.orch_clone / ".git" / "hooks" / "pre-push"
        hook.write_text(f"""#!/bin/bash
git config remote.origin.url "{self.tmp}/gone.git"
exit 1
""", encoding="utf-8")
        hook.chmod(0o755)

    def assert_line_kept(self, line):
        """The supervisor's line is still in the orchestrator's clone, and still uncommitted."""
        self.assertTrue((self.orch_clone / UPDATES).read_text(encoding="utf-8").endswith(line))
        self.assertEqual(self.ok(["git", "-C", self.orch_clone, "status", "--porcelain"]),
                         f"M {UPDATES}")

    def settings_path(self):
        return self.worker_home / ".claude" / "settings.json"

    def in_worker(self, path):
        return str(self.worker_home / path)

    def claude_args(self):
        self.wait_for(self.worker_file("claude-cwd"))
        return self.worker_file("claude-args").read_text(encoding="utf-8").split("\0")[:-1]

    def given_dirs(self):
        """Return the --add-dir values, each of which must stand before the other options."""
        args = self.claude_args()
        first_other = args.index("--model")
        self.assertEqual(args[0:first_other:2], ["--add-dir"] * (first_other // 2))
        self.assertEqual(first_other % 2, 0)
        return args[1:first_other:2]


class StartPreconditionTest(StartCase):
    def test_start_refuses_a_prompt_that_fails_validate(self):
        self.replace_in_prompt("UNATTENDED:", "UNWATCHED:")
        self.assert_refused(self.start(), "validate")

    def test_start_refuses_a_prompt_for_another_unit(self):
        self.assert_refused(self.start(unit="other"), "validate")
        self.assert_refused(self.start(role="rev"), "validate")

    def test_start_refuses_when_the_lock_exists(self):
        self.lock().write_text("session=jig-impl-old\n", encoding="utf-8")
        self.assert_refused(self.start(), "lock")
        self.assertEqual(self.lock().read_text(encoding="utf-8"), "session=jig-impl-old\n")

    def test_start_refuses_when_the_conf_account_differs(self):
        self.write_conf(self.home, IMPL_ACCOUNT="someone")
        self.assert_refused(self.start(), "account")

    def test_start_refuses_while_another_command_holds_the_lock_of_the_clone(self):
        # A fixture process holds the lock of the orchestrator's clone as a jig close
        # for longer than the wait of 2 seconds: jig start refuses for the status,
        # names the holder, and starts nothing, with no lock of the account.
        holder = hold_clone_lock(self, self.base_env(), command="close", unit="u7")
        result = run([JIG, "start", "jig", "impl", "demo", self.prompt, "--expected", "45"],
                     env=self.base_env(JIG_START_SETTLE=str(SHORT_SETTLE),
                                       JIG_CLONE_LOCK_WAIT="2"))
        self.assert_refused(result, "status")
        self.assertIn(f"the -dev clone {self.orch_clone} is held by jig close u7 "
                      f"(pid {holder.pid}); waited 2 s", result.stderr)
        self.assertFalse(self.lock().exists())

    def test_start_refuses_when_origin_cannot_be_fetched(self):
        self.ok(["git", "-C", self.worker_clone, "remote", "set-url", "origin",
                 self.tmp / "gone.git"])
        self.assert_refused(self.start(), "fetch")

    def test_start_refuses_when_another_branch_is_checked_out(self):
        self.ok(["git", "-C", self.worker_clone, "checkout", "-q", "-b", "elsewhere"])
        self.assert_refused(self.start(), "branch")

    def test_start_refuses_a_dirty_tree(self):
        (self.worker_clone / "stray.txt").write_text("stray\n", encoding="utf-8")
        self.assert_refused(self.start(), "clean")

    def test_start_accepts_a_worker_clone_whose_only_change_is_the_update_log(self):
        # The supervisor appends to the update log between commits, so a clone with that
        # one file changed counts as clean, whether the file is tracked yet or not.
        self.append_idle_line(self.worker_clone)
        self.assertEqual(self.worker_alone("--approved-tag", "spec-p0", "--stage", "check")
                         .returncode, 0)
        (self.worker_clone / UPDATES).unlink()
        self.track_update_log()
        self.ok(["git", "-C", self.worker_clone, "pull", "-q", "--ff-only", "origin", "master"])
        self.append_idle_line(self.worker_clone)
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_start_refuses_a_worker_clone_with_another_change_beside_the_update_log(self):
        self.append_idle_line(self.worker_clone)
        (self.worker_clone / "stray.txt").write_text("stray\n", encoding="utf-8")
        result = self.start()
        self.assert_refused(result, "clean")
        self.assertIn("stray.txt", result.stderr)

    def test_start_refuses_a_branch_that_cannot_fast_forward(self):
        (self.worker_clone / "local.md").write_text("local\n", encoding="utf-8")
        self.git_commit_all(self.worker_clone)
        self.push_from_seed()
        self.assert_refused(self.start(), "fast-forward")

    def test_start_refuses_a_head_ahead_of_origin(self):
        # With no earlier start of the ID, a local commit is not the unit's own, so the
        # start refuses it as a failed fast-forward.
        (self.worker_clone / "local.md").write_text("local\n", encoding="utf-8")
        self.git_commit_all(self.worker_clone)
        self.assert_refused(self.start(), "fast-forward")

    def test_start_refuses_a_tag_that_is_only_local(self):
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: spec-p0, kickoff-r3.")
        self.ok(["git", "-C", self.worker_clone, "tag", "kickoff-r3"])
        self.assert_refused(self.start(), "tag")

    def test_start_refuses_a_spec_tag_missing_on_origin(self):
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: spec-p9.")
        self.assert_refused(self.start(), "tag")

    def test_start_refuses_a_spec_tag_of_another_form(self):
        # The letter of a phase is one lower-case letter, so a capital letter or two
        # letters are refused too.
        self.assert_tag_form_refused(
            ("spec-p0x2", "spec-p0r2x", "spec-p0r2-1", "spec-p0B", "spec-p0bb", "spec-p0Br1",
             "spec-p0bbr1"),
            "Spec tag: {tag}.", "the spec tag {tag} on the ROLE line is not")

    def test_start_refuses_an_impl_tag_with_a_capital_or_a_second_letter(self):
        # Each tag is on origin, so that only its form can refuse it. Without the check
        # of each word that starts like a phase tag, the start would skip the word and
        # go ahead. The check of the prompt's form, which runs first, refuses it.
        self.assert_tag_form_refused(("impl-p0B", "impl-p0bb"), "Spec tag: spec-p0, {tag}.",
                                     "the tag {tag} on the ROLE line is not")

    def test_start_checks_an_impl_tag_of_a_letter_phase_on_origin(self):
        # The impl tag of the phase 0b, between phases 0 and 1, is read on the ROLE
        # line: the start refuses it while origin lacks it and goes ahead once origin
        # has it.
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: spec-p0, impl-p0b.")
        result = self.start()
        self.assert_refused(result, "tag")
        self.assertIn("impl-p0b", result.stderr)
        self.push_tag("impl-p0b")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_start_refuses_a_version_line_tag_missing_on_origin(self):
        # The worker clone has the tag, but origin does not, and origin decides.
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: spec-1.2.")
        self.ok(["git", "-C", self.worker_clone, "tag", "spec-1.2"])
        result = self.start()
        self.assert_refused(result, "tag")
        self.assertIn("spec-1.2 is not on origin", result.stderr)

    def test_start_refuses_a_version_line_tag_of_a_bad_form(self):
        # Each tag is on origin, so that only its form can refuse it; without the form
        # check, the start would read spec-1.2 out of either and go ahead. The check of
        # the prompt's form, which runs first, refuses it.
        self.push_tag("spec-1.2")
        self.assert_tag_form_refused(("spec-1.2.3", "spec-1.2r1.4"), "Spec tag: {tag}.",
                                     "the spec tag {tag} on the ROLE line is not")

    def test_start_and_validate_refuse_each_bad_tag_word_with_the_same_line(self):
        # Each word stands on the ROLE line of the good prompt, after "Spec tag:" or
        # beside the spec tag, and is on origin, so that only its form can refuse it.
        # jig validate prompt gives one failure line for it, and jig start is refused
        # with that same line, which carries the refusal text of the word's form.
        original = self.prompt.read_text(encoding="utf-8")
        spec_forms = "spec-pN, spec-p<N>r<M>, spec-pNx, spec-pNxrM, spec-X.Y or spec-X.YrM"
        phase_forms = "spec-pN, spec-p<N>r<M>, impl-pN, spec-pNx, spec-pNxrM or impl-pNx"
        cases = [(f"Spec tag: {tag}.", f"the spec tag {tag} on the ROLE line is not "
                  f"{spec_forms}") for tag in ("spec-p0B", "spec-p0bb", "spec-1.2.3")]
        cases += [(f"Spec tag: spec-p0, {tag}.", f"the tag {tag} on the ROLE line is not "
                   f"{phase_forms}") for tag in ("impl-p0B", "spec-p0rN", "impl-p0x1")]
        for words, refusal in cases:
            with self.subTest(words=words):
                tag = words.split()[-1].rstrip(".")
                self.push_tag(tag)
                self.prompt.write_text(original.replace("Spec tag: spec-p0.", words),
                                       encoding="utf-8")
                checked = run([ROOT / "libexec" / "jig-validate", "prompt", self.prompt],
                              env=self.base_env())
                self.assertEqual(checked.returncode, 1, checked.stderr)
                # The fixture project's profile has no clean room value, and the line
                # that says so is not a failure.
                failures = [line for line in checked.stderr.splitlines()
                            if line.startswith("jig validate: ")]
                self.assertEqual(failures, [f"jig validate: {self.prompt}: line 8: {refusal}"])
                result = self.start()
                self.assert_refused(result, "validate")
                self.assertIn(failures[0], result.stderr)

    def test_start_refuses_the_role_line_with_a_placeholder_for_the_newest_tag(self):
        # The ROLE line names a tag and then, in words, a newer one with the letter N
        # for its revision. The placeholder has no tag form, so the start is refused
        # before it reads origin.
        self.replace_in_prompt(
            "Spec tag: spec-p0.",
            "Spec tag: spec-p0, or the newest spec-p0rN tag on origin when it is newer.")
        result = self.start()
        self.assert_refused(result, "validate")
        self.assertIn("the tag spec-p0rN on the ROLE line is not spec-pN, spec-p<N>r<M>, "
                      "impl-pN, spec-pNx, spec-pNxrM or impl-pNx", result.stderr)

    def test_start_accepts_each_tag_form_on_the_role_line(self):
        # Every phase form stands beside the spec tag on the ROLE line, and every spec
        # form after "Spec tag:" in turn, each tag on origin. Each spec tag after the
        # first is on a commit of its own that adds a file named after it. Each start
        # goes ahead and puts the approved worktree at the commit of its spec tag, the
        # revision, letter phase and version line forms included. The conf file's line
        # is master, not 1.2: jig start takes the tag as it is and leaves the comparison
        # of X.Y with the line to jig tag.
        phase_tags = ("spec-p0r1", "impl-p0", "spec-p0b", "spec-p0br1", "impl-p0b")
        spec_tags = ("spec-p0", "spec-p0r1", "spec-p0b", "spec-p0br1", "spec-1.2",
                     "spec-1.2r1")
        tagged = {"spec-p0": "specs/spec.md"}
        for tag in ("impl-p0", "impl-p0b", *spec_tags[1:]):
            if tag in spec_tags:
                self.push_from_seed(f"{tag}.md")
                tagged[tag] = f"{tag}.md"
            self.push_tag(tag)
        original = self.prompt.read_text(encoding="utf-8")
        worktree = self.worker_home / "ws" / "src" / "jig-dev-approved"
        for tag in spec_tags:
            with self.subTest(tag=tag):
                self.prompt.write_text(original.replace(
                    "Spec tag: spec-p0.", f"Spec tag: {tag}, beside {', '.join(phase_tags)}."),
                    encoding="utf-8")
                result = self.start()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.ok(["git", "-C", worktree, "rev-parse", "HEAD"]),
                                 self.ok(["git", "-C", self.origin, "rev-parse",
                                          f"{tag}^{{commit}}"]))
                self.assertTrue((worktree / tagged[tag]).is_file())
                self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
                self.lock().unlink()

    def test_start_refuses_a_revision_tag_on_the_role_line_missing_on_origin(self):
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: spec-p0, spec-p0r3.")
        self.assert_refused(self.start(), "tag")

    def test_start_refuses_a_spec_tag_split_over_two_lines_before_it_reads_the_tag(self):
        # "Spec" ends one line of the ROLE section and "tag:" starts the next, after the
        # indent of a continuation line. jig start refuses at its check of the prompt's
        # form, with the line that names the split, before it looks for a tag at all.
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec\n  tag: spec-p0.")
        result = self.start()
        self.assert_refused(result, "validate")
        self.assertIn("splits 'Spec tag:' over two lines", result.stderr)

    def test_start_refuses_an_implementer_prompt_without_a_spec_tag(self):
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: none.")
        self.assert_refused(self.start(), "tag")

    def test_start_refuses_a_kickoff_tag_as_the_approved_tag_once_origin_has_a_spec_tag(self):
        # The kickoff tag is on origin, so only the spec tag beside it can refuse it: first
        # the fixture's plain phase tag, then an annotated version-line tag alone.
        self.push_annotated_tag("kickoff-r1")
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: kickoff-r1.")
        result = self.start()
        self.assert_refused(result, "tag")
        self.assertIn("origin holds the spec tag spec-p0: the project has an approved spec",
                      result.stderr)
        self.drop_spec_tag_from_origin()
        self.push_annotated_tag("spec-1.2r1")
        result = self.start()
        self.assert_refused(result, "tag")
        self.assertIn("origin holds the spec tag spec-1.2r1", result.stderr)
        self.assertFalse((self.worker_home / "ws" / "src" / "jig-dev-approved").exists())

    def test_start_counts_the_spec_tags_of_a_letter_phase_against_a_kickoff_tag(self):
        # Origin holds no tag of the older spec forms, only a spec tag of the phase 0b
        # and then only its revision; each one is an approved spec, so the kickoff tag
        # is refused as the approved tag.
        self.push_annotated_tag("kickoff-r1")
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: kickoff-r1.")
        self.drop_spec_tag_from_origin()
        for tag in ("spec-p0b", "spec-p0br1"):
            with self.subTest(tag=tag):
                self.push_annotated_tag(tag)
                result = self.start()
                self.assert_refused(result, "tag")
                self.assertIn(f"origin holds the spec tag {tag}", result.stderr)
                self.ok(["git", "-C", self.origin, "tag", "-d", tag])

    def test_start_refuses_a_kickoff_tag_as_the_approved_tag_in_a_review_too(self):
        # A review in the implementer account gets the approved worktree, so the same
        # rule holds for it.
        self.push_annotated_tag("kickoff-r1")
        self.replace_in_prompt("jig-impl-demo (implementer,", "jig-rev-demo (implementer,")
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: kickoff-r1.")
        result = self.start(role="rev")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("refused: tag:", result.stderr)
        self.assertIn("the project has an approved spec", result.stderr)

    def test_start_refuses_a_kickoff_tag_missing_on_origin(self):
        # With no spec tag on origin the kickoff tag would be taken, but it must exist there.
        self.drop_spec_tag_from_origin()
        self.ok(["git", "-C", self.worker_clone, "tag", "kickoff-r4"])
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: kickoff-r4.")
        result = self.start()
        self.assert_refused(result, "tag")
        self.assertIn("kickoff-r4 is not on origin", result.stderr)

    def test_start_refuses_a_model_other_than_the_prompts(self):
        self.assert_refused(self.start("--model", "claude-sonnet-5-5"), "model")
        self.assert_refused(self.start("--model", "sonnet"), "model")

    def test_start_refuses_a_model_it_cannot_select(self):
        self.replace_in_prompt("this unit needs Opus.", "this unit needs Gemini.")
        self.assert_refused(self.start(), "model")

    def test_start_refuses_in_the_order_of_the_spec(self):
        self.replace_in_prompt("UNATTENDED:", "UNWATCHED:")
        self.lock().write_text("old\n", encoding="utf-8")
        self.write_conf(self.home, IMPL_ACCOUNT="someone")
        self.ok(["git", "-C", self.worker_clone, "remote", "set-url", "origin",
                 self.tmp / "gone.git"])
        self.assert_refused(self.start("--model", "sonnet"), "validate")
        self.replace_in_prompt("UNWATCHED:", "UNATTENDED:")
        self.assert_refused(self.start("--model", "sonnet"), "lock")
        self.lock().unlink()
        self.assert_refused(self.start("--model", "sonnet"), "account")
        self.write_conf(self.home)
        self.assert_refused(self.start("--model", "sonnet"), "fetch")
        self.ok(["git", "-C", self.worker_clone, "remote", "set-url", "origin", self.origin])
        self.ok(["git", "-C", self.worker_clone, "checkout", "-q", "-b", "elsewhere"])
        self.assert_refused(self.start("--model", "sonnet"), "branch")
        self.ok(["git", "-C", self.worker_clone, "checkout", "-q", "master"])
        (self.worker_clone / "stray.txt").write_text("stray\n", encoding="utf-8")
        self.assert_refused(self.start("--model", "sonnet"), "clean")
        (self.worker_clone / "stray.txt").unlink()
        self.assert_refused(self.start("--model", "sonnet"), "model")

    def test_start_refuses_when_the_worker_cannot_be_reached(self):
        (self.worker_home / "ssh-fails").touch()
        self.assert_refused(self.start(), "ssh")

    def test_start_refuses_when_the_two_accounts_disagree_on_the_branch(self):
        self.write_conf(self.worker_home, BRANCH="other")
        self.assert_refused(self.start(), "conf")

    def test_start_refuses_without_a_conf_file(self):
        (self.home / ".config" / "jig" / "jig.conf").unlink()
        self.assert_refused(self.start(), "conf")

    def test_start_refuses_a_live_session_of_that_name(self):
        self.assertEqual(self.tmux("new-session", "-d", "-s", SESSION, "sleep 300").returncode, 0)
        result = self.start()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("refused: session:", result.stderr)
        self.assertFalse(self.lock().exists())
        self.assertEqual(set(self.origin_subjects()), {"fixture"})


class StartRunTest(StartCase):
    def test_start_commits_the_status_line_alone_and_brings_the_worker_to_it(self):
        before = self.origin_head()
        (self.orch_clone / "not-mine.txt").write_text("the orchestrator's\n", encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.origin_subjects()[0], "status: demo start")
        body = self.ok(["git", "-C", self.origin, "log", "-1", "--format=%b", "master"])
        self.assertEqual(body, f"Co-Authored-By: Claude <{CO_AUTHOR_ADDRESS}>")
        self.assertEqual(self.ok(["git", "-C", self.origin, "show", "--name-only", "--format=",
                                  "master"]), "impl/log/status.log")
        log = (self.orch_clone / "impl" / "log" / "status.log").read_text(encoding="utf-8")
        self.assertRegex(log, rf"^\S+T\S+ demo start started {before}\n\Z")
        self.assertEqual(self.ok(["git", "-C", self.worker_clone, "rev-parse", "HEAD"]),
                         self.origin_head())
        self.assertTrue((self.orch_clone / "not-mine.txt").exists())

    def test_start_reaches_the_prompts_account_by_the_ssh_variable(self):
        self.assertEqual(self.start().returncode, 0)
        targets = self.worker_file("ssh-targets").read_text(encoding="utf-8").split()
        self.assertEqual(set(targets), {"implementer@localhost"})

    def test_start_pushes_after_one_rebase_when_origin_moved(self):
        self.race_next_push()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.origin_subjects()[:2], ["status: demo start", "raced"])
        self.assertEqual(self.ok(["git", "-C", self.worker_clone, "rev-parse", "HEAD"]),
                         self.origin_head())

    def test_start_keeps_an_uncommitted_update_log_line_through_a_refused_push(self):
        # The supervisor's idle line waits uncommitted in the orchestrator's clone when
        # the status push loses a race; the one rebase carries the line along.
        line = self.track_update_log()
        self.race_next_push()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.origin_subjects()[:2], ["status: demo start", "raced"])
        self.assert_line_kept(line)

    def test_start_starts_nothing_when_the_status_push_is_refused(self):
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        before = self.origin_head()
        self.assert_refused(self.start(), "status")
        self.assertFalse(self.lock().exists())
        self.assertEqual(self.ok(["git", "-C", self.orch_clone, "rev-parse", "HEAD"]), before)
        self.assertEqual(self.ok(["git", "-C", self.orch_clone, "status", "--porcelain"]), "")

    def test_start_leaves_no_status_line_behind_when_its_commit_fails(self):
        # A hook of the orchestrator's clone makes the status commit fail. The start is
        # refused and the line it appended is gone, so that no close refuses it and the
        # next start does not send it out with its own: after the hook is gone, origin
        # gets exactly one start line.
        hook = self.orch_clone / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        result = self.start()
        self.assert_refused(result, "status")
        self.assertIn("cannot commit impl/log/status.log", result.stderr)
        self.assertFalse(self.lock().exists())
        self.assertEqual(self.ok(["git", "-C", self.orch_clone, "status", "--porcelain", "--",
                                  "impl/log/status.log"]), "")
        hook.unlink()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.ok(["git", "-C", self.origin, "show", "master:impl/log/status.log"])
        self.assertEqual(len(log.splitlines()), 1, log)
        self.assertRegex(log, r"^\S+ demo start started \S+$")

    def test_start_refuses_an_orchestrator_clone_with_unpushed_commits(self):
        (self.orch_clone / "mine.md").write_text("mine\n", encoding="utf-8")
        self.git_commit_all(self.orch_clone)
        self.assert_refused(self.start(), "status")

    def test_start_merges_the_effort_and_keeps_the_other_settings(self):
        path = self.worker_clone / ".claude" / "settings.local.json"
        path.parent.mkdir()
        path.write_text(json.dumps({
            "permissions": {"defaultMode": "auto"},
            "modelSettings": {"claude-sonnet-5-5": {"effortLevel": "low", "other": 1}},
        }), encoding="utf-8")
        # The account's own settings, with jig's hooks beside the effort, stay as they are.
        account_settings = self.settings_path()
        account_text = json.dumps(jig_unit_state.with_hooks({"effortLevel": "low"}))
        account_settings.write_text(account_text, encoding="utf-8")

        self.assertEqual(self.start("--effort", "max").returncode, 0)
        settings = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(settings["permissions"]["defaultMode"], "auto")
        self.assertEqual(settings["effortLevel"], "max")
        self.assertEqual(settings["modelSettings"]["claude-opus-5-5"], {"effortLevel": "max"})
        self.assertEqual(settings["modelSettings"]["claude-sonnet-5-5"],
                         {"effortLevel": "low", "other": 1})
        self.assertEqual(account_settings.read_text(encoding="utf-8"), account_text)

    def test_start_sets_auto_mode_in_a_clone_with_no_local_settings(self):
        path = self.worker_clone / ".claude" / "settings.local.json"
        self.assertFalse(path.exists())
        self.assertEqual(self.start().returncode, 0)
        settings = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(settings["permissions"],
                         {"defaultMode": "auto", "allow": ["Bash(jig ctx:*)"]})

    def test_start_keeps_a_permission_mode_the_clone_names(self):
        path = self.worker_clone / ".claude" / "settings.local.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"permissions": {"defaultMode": "acceptEdits",
                                                    "allow": ["Bash(make:*)"]}}),
                        encoding="utf-8")
        self.assertEqual(self.start().returncode, 0)
        settings = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(settings["permissions"],
                         {"defaultMode": "acceptEdits",
                          "allow": ["Bash(make:*)", "Bash(jig ctx:*)"]})

    def test_start_adds_the_jig_ctx_rule_once_and_keeps_every_other_rule_and_key(self):
        # A clone with its own allow and deny rules gets the rule for jig ctx after them,
        # and a second start, after the first unit ended, adds no second copy.
        path = self.worker_clone / ".claude" / "settings.local.json"
        path.parent.mkdir()
        permissions = {"allow": ["Bash(make:*)", "Read(~/ws/**)"], "deny": ["Bash(rm:*)"],
                       "additionalDirectories": ["/tmp"]}
        path.write_text(json.dumps({"permissions": permissions, "env": {"A": "1"}}),
                        encoding="utf-8")
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
        self.lock().unlink()
        self.assertEqual(self.start().returncode, 0)
        settings = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(settings["permissions"]["allow"],
                         ["Bash(make:*)", "Read(~/ws/**)", "Bash(jig ctx:*)"])
        self.assertEqual(settings["permissions"]["deny"], ["Bash(rm:*)"])
        self.assertEqual(settings["permissions"]["additionalDirectories"], ["/tmp"])
        self.assertEqual(settings["env"], {"A": "1"})

    def test_start_keeps_a_jig_ctx_rule_the_clone_already_has_once(self):
        path = self.worker_clone / ".claude" / "settings.local.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"permissions": {"allow": ["Bash(jig ctx:*)"]}}),
                        encoding="utf-8")
        self.assertEqual(self.start().returncode, 0)
        settings = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(settings["permissions"]["allow"], ["Bash(jig ctx:*)"])

    def test_start_refuses_an_allow_list_that_is_not_a_list(self):
        # A rule written as one string is not a list of rules; jig start does not guess
        # what was meant, refuses with the kind settings, and leaves the file as it was.
        path = self.worker_clone / ".claude" / "settings.local.json"
        path.parent.mkdir()
        text = json.dumps({"permissions": {"allow": "Bash(make:*)"}})
        path.write_text(text, encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("refused: settings:", result.stderr)
        self.assertIn("permissions.allow that is not a list", result.stderr)
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        self.assertNotEqual(self.tmux("has-session", "-t", f"={SESSION}").returncode, 0)
        self.assertFalse(self.worker_file("claude-args").exists())

    def test_start_sets_high_effort_by_default(self):
        self.assertEqual(self.start().returncode, 0)
        path = self.worker_clone / ".claude" / "settings.local.json"
        settings = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(settings["effortLevel"], "high")
        self.assertEqual(settings["modelSettings"]["claude-opus-5-5"]["effortLevel"], "high")

    def test_start_copies_the_prompt_and_its_inbox(self):
        inbox = self.prompt.parent / "demo"
        inbox.mkdir()
        (inbox / "note.txt").write_text("for the unit\n", encoding="utf-8")
        self.assertEqual(self.start().returncode, 0)
        target = self.worker_home / "ws" / "prompts" / "jig"
        self.assertEqual((target / "demo.md").read_text(encoding="utf-8"),
                         self.prompt.read_text(encoding="utf-8"))
        self.assertEqual((target / "demo" / "note.txt").read_text(encoding="utf-8"),
                         "for the unit\n")

    def test_start_puts_the_approved_worktree_at_the_tag_read_only(self):
        self.assertEqual(self.start().returncode, 0)
        worktree = self.worker_home / "ws" / "src" / "jig-dev-approved"
        spec = worktree / "specs" / "spec.md"
        self.assertEqual(spec.read_text(encoding="utf-8"), "the approved spec\n")
        self.assertEqual(self.ok(["git", "-C", worktree, "rev-parse", "HEAD"]),
                         self.ok(["git", "-C", self.origin, "rev-parse", "spec-p0^{commit}"]))
        for path in (spec, spec.parent, worktree):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o222, 0, path)

    def test_start_moves_the_approved_worktree_to_a_newer_tag(self):
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
        self.lock().unlink()
        self.ok(["git", "-C", self.seed, "pull", "-q", "origin", "master"])
        (self.seed / "specs" / "spec.md").write_text("the next spec\n", encoding="utf-8")
        self.git_commit_all(self.seed)
        self.ok(["git", "-C", self.seed, "tag", "spec-p1"])
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", "master", "spec-p1"])
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: spec-p1.")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        spec = self.worker_home / "ws" / "src" / "jig-dev-approved" / "specs" / "spec.md"
        self.assertEqual(spec.read_text(encoding="utf-8"), "the next spec\n")
        self.assertEqual(stat.S_IMODE(spec.stat().st_mode) & 0o222, 0)

    def test_start_puts_the_approved_worktree_at_a_kickoff_tag_before_any_spec_tag(self):
        # Origin holds the kickoff record's tag and no spec tag, so the implementer unit
        # starts with the read-only worktree at the kickoff tag.
        self.push_kickoff_record("kickoff-r1")
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: kickoff-r1.")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        worktree = self.worker_home / "ws" / "src" / "jig-dev-approved"
        record = worktree / "specs" / "00-kickoff.md"
        self.assertEqual(record.read_text(encoding="utf-8"), "the kickoff record\n")
        self.assertEqual(self.ok(["git", "-C", worktree, "rev-parse", "HEAD"]),
                         self.ok(["git", "-C", self.origin, "rev-parse", "kickoff-r1^{commit}"]))
        for path in (record, record.parent, worktree):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o222, 0, path)

    def test_start_gives_a_review_in_the_implementer_account_the_kickoff_worktree(self):
        self.push_kickoff_record("kickoff-r1")
        self.replace_in_prompt("jig-impl-demo (implementer,", "jig-rev-demo (implementer,")
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: kickoff-r1.")
        result = self.start(role="rev")
        self.assertEqual(result.returncode, 0, result.stderr)
        worktree = self.worker_home / "ws" / "src" / "jig-dev-approved"
        self.assertEqual(self.ok(["git", "-C", worktree, "rev-parse", "HEAD"]),
                         self.ok(["git", "-C", self.origin, "rev-parse", "kickoff-r1^{commit}"]))

    def test_start_keeps_the_spec_tag_as_the_approved_tag_beside_a_kickoff_tag(self):
        # A ROLE line that names a spec tag starts as before when origin also holds a
        # kickoff tag, named on the line or not: the worktree goes to the spec tag. The
        # kickoff tag sits on a later commit, so the worktree shows which tag it took.
        self.push_from_seed()
        self.push_annotated_tag("kickoff-r1")
        for line in ("Spec tag: spec-p0.", "Spec tag: spec-p0, kickoff-r1."):
            with self.subTest(line=line):
                self.prompt.write_text(GOOD_PROMPT.read_text(encoding="utf-8").replace(
                    "Spec tag: spec-p0.", line), encoding="utf-8")
                result = self.start()
                self.assertEqual(result.returncode, 0, result.stderr)
                worktree = self.worker_home / "ws" / "src" / "jig-dev-approved"
                self.assertEqual(self.ok(["git", "-C", worktree, "rev-parse", "HEAD"]),
                                 self.ok(["git", "-C", self.origin, "rev-parse",
                                          "spec-p0^{commit}"]))
                self.assertEqual(self.tmux("kill-session", "-t", f"={SESSION}").returncode, 0)
                self.lock().unlink()

    def test_start_lets_a_spec_unit_name_the_kickoff_tag_while_origin_has_a_spec_tag(self):
        # Outside the implementer account the kickoff tag is no approved tag: it only has
        # to be on origin, so a spec tag there does not refuse the start.
        self.push_annotated_tag("kickoff-r3")
        self.replace_in_prompt("jig-impl-demo (implementer,", "jig-spec-demo (specwriter,")
        self.replace_in_prompt("Spec tag: spec-p0.", "Spec tag: kickoff-r3.")
        result = self.start(role="spec")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.worker_home / "ws" / "src" / "jig-dev-approved").exists())
        self.assertEqual(self.tmux("has-session", "-t", "=jig-spec-demo").returncode, 0)

    def test_start_gives_a_spec_unit_no_worktree(self):
        self.replace_in_prompt("jig-impl-demo (implementer,", "jig-spec-demo (specwriter,")
        result = self.start(role="spec")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.worker_home / "ws" / "src" / "jig-dev-approved").exists())
        self.assertTrue((self.lock_dir / "jig-specwriter").exists())
        self.assertEqual(self.tmux("has-session", "-t", "=jig-spec-demo").returncode, 0)

    def test_start_gives_a_review_in_either_account_its_own_lock(self):
        self.replace_in_prompt("jig-impl-demo (implementer,", "jig-rev-demo (specwriter,")
        self.assertEqual(self.start(role="rev").returncode, 0)
        self.assertTrue((self.lock_dir / "jig-specwriter").exists())
        self.assertFalse((self.worker_home / "ws" / "src" / "jig-dev-approved").exists())

    def test_start_runs_claude_in_tmux_with_the_prompt_as_first_message(self):
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.tmux("has-session", "-t", f"={SESSION}").returncode, 0)
        self.wait_for(self.worker_file("claude-cwd"))
        args = self.worker_file("claude-args").read_text(encoding="utf-8").split("\0")[:-1]
        self.assertEqual(args, ["--add-dir", self.in_worker("ws/prompts/jig"),
                                "--add-dir", self.in_worker("ws/reviews/jig"),
                                "--add-dir", self.in_worker("ws/src/jig-dev-approved"),
                                "--model", "claude-opus-5-5", "--name", SESSION,
                                self.prompt.read_text(encoding="utf-8").rstrip("\n")])
        self.assertEqual(self.worker_file("claude-cwd").read_text(encoding="utf-8").strip(),
                         str(self.worker_clone))

    def test_start_passes_a_named_model_through(self):
        self.replace_in_prompt("this unit needs Opus.", "this unit needs claude-opus-5-1.")
        self.assertEqual(self.start().returncode, 0)
        self.assertIn("claude-opus-5-1", self.claude_args())

    def test_start_selects_the_model_from_the_prompt_and_the_model_option(self):
        # Each case gives the family or model that the prompt names, and the value of
        # --model or none. jig start picks the model that it passes to Claude Code with
        # the same function, so these cases run it in process, and
        # test_start_passes_a_named_model_through proves that the pick reaches Claude Code.
        opus = GOOD_PROMPT.read_text(encoding="utf-8")
        self.assertIn("this unit needs Opus.", opus)
        fable = opus.replace("this unit needs Opus.", "this unit needs Fable.")
        start = load_start()
        cases = (
            # The prompt names Opus, and --model gives the same family by its name: the
            # start runs the newest Opus model.
            ("the family name of the prompt as model", opus, "Opus", "claude-opus-5-5"),
            # The prompt names Opus, and --model gives a model ID of that family: the
            # start runs that exact model.
            ("a model ID of the prompt's family as model", opus, "claude-opus-5-1",
             "claude-opus-5-1"),
            # A review prompt names only the family, so the start must pick the newest
            # Fable model and not an older one.
            ("the newest Fable for the family name", fable, None, "claude-fable-5-2"),
        )
        for name, text, given, expected in cases:
            with self.subTest(name):
                self.assertEqual(start.select_model(text, given), expected)

    def test_start_takes_the_lock_and_writes_the_expected_minutes_beside_it(self):
        self.assertEqual(self.start().returncode, 0)
        self.assertIn(f"session={SESSION}\n", self.lock().read_text(encoding="utf-8"))
        beside = self.lock_dir / "jig-implementer.expected"
        self.assertEqual(beside.read_text(encoding="utf-8"), "45\n")

    def test_start_defaults_to_the_lock_path_of_the_spec(self):
        text = WORKER.read_text(encoding="utf-8")
        self.assertIn('os.environ.get("JIG_LOCK_DIR", "/run/jig/lock")) / f"{project}-{account}"',
                      text)

    def test_start_tees_and_a_restart_appends(self):
        self.assertEqual(self.start().returncode, 0)
        tee = self.worker_home / "ws" / "reviews" / "jig" / "out" / "demo.txt"
        self.wait_for(tee, "double claude output")
        first = tee.read_text(encoding="utf-8")
        self.tmux("kill-session", "-t", f"={SESSION}")
        self.lock().unlink()
        (self.worker_home / "claude-dialog").write_text("second run marker\n", encoding="utf-8")
        self.assertEqual(self.start().returncode, 0)
        self.wait_for(tee, "second run marker")
        self.assertTrue(tee.read_text(encoding="utf-8").startswith(first))

    def test_start_names_the_trust_dialog_and_does_not_answer_it(self):
        (self.worker_home / "claude-dialog").write_text(DIALOG, encoding="utf-8")
        result = self.start(settle=LIMIT)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("folder-trust dialog", result.stderr)
        self.assertIn(SESSION, result.stderr)
        self.assertEqual(self.tmux("has-session", "-t", f"={SESSION}").returncode, 0)
        self.assertTrue(self.lock().exists())
        self.assertFalse(self.worker_file("claude-answered").exists())

    def test_start_refuses_a_trust_dialog_drawn_two_seconds_after_the_start(self):
        # Claude Code draws the folder-trust dialog only after a busy host's delay. The
        # worker still watches the session then, so the start is refused at the dialog.
        (self.worker_home / "claude-dialog").write_text(DIALOG, encoding="utf-8")
        (self.worker_home / "claude-dialog-delay").write_text(str(BUSY_DELAY),
                                                              encoding="utf-8")
        result = self.start(settle=LIMIT)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("folder-trust dialog", result.stderr)
        self.assertFalse(self.worker_file("claude-answered").exists())

    def test_start_passes_a_pane_without_the_dialog(self):
        # The pane shows text that only starts like the trust dialog. The watch runs
        # long enough for the fixture to draw it, and the start still passes.
        (self.worker_home / "claude-dialog").write_text("Quick safety first\n", encoding="utf-8")
        self.assertEqual(self.start(settle=START_SETTLE).returncode, 0)

    def test_start_keeps_the_lock_for_close_dead_when_the_session_ends_at_once(self):
        (self.worker_home / "claude-exits").touch()
        result = self.start(settle=LIMIT)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("refused: session:", result.stderr)
        self.assertIn("jig close --dead jig demo", result.stderr)
        # The start line is on origin; the lock keeps what jig close --dead needs.
        self.assertEqual(self.origin_subjects()[0], "status: demo start")
        self.assertIn(f"session={SESSION}\nstart=", self.lock().read_text(encoding="utf-8"))
        self.assertTrue((self.lock_dir / "jig-implementer.expected").exists())

    def test_start_worker_alone_frees_the_lock_when_the_session_ends_at_once(self):
        self.write_conf(self.worker_home)
        (self.worker_home / "claude-exits").touch()
        result = self.worker_alone("--approved-tag", "spec-p0", settle=LIMIT)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("refused: session:", result.stderr)
        self.assertFalse(self.lock().exists())
        self.assertFalse((self.lock_dir / "jig-implementer.expected").exists())

    def test_start_loses_a_lock_race_at_the_launch(self):
        self.write_conf(self.worker_home)
        self.lock().write_text("other\n", encoding="utf-8")
        result = self.worker_alone("--stage", "launch", "--approved-tag", "spec-p0")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("refused: lock:", result.stderr)
        self.assertEqual(self.lock().read_text(encoding="utf-8"), "other\n")
        self.assertFalse(self.worker_file("claude-args").exists())


class StartLocalCommitsTest(StartCase):
    """Commits of the worker's -dev clone that origin lacks, at a restart and at a first start.

    A unit that stopped with a commit it could not push leaves that commit in the clone.
    A restart of the same ID must keep it; a start of another ID must not take it over.
    """

    def progress(self, unit="demo"):
        return self.worker_home / "ws" / "reviews" / "jig" / f"{unit}-progress.md"

    def write_progress(self):
        self.progress().parent.mkdir(parents=True, exist_ok=True)
        self.progress().write_text("# demo progress\n- step 1: done\n", encoding="utf-8")

    def commit_in(self, clone, name, text, subject):
        (clone / name).write_text(text, encoding="utf-8")
        self.ok(["git", "-C", clone, "add", "-A"])
        self.ok(["git", "-C", clone, "commit", "-q", "--no-verify", "-m", subject])
        return self.ok(["git", "-C", clone, "rev-parse", "--short", "HEAD"])

    def push_from_seed_as(self, name, text, subject):
        self.commit_in(self.seed, name, text, subject)
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", "master"])

    def push_earlier_start_line(self):
        """Put a start line of the ID into the status log on origin, as an earlier start did."""
        log = self.seed / "impl" / "log" / "status.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("2026-11-30T10:00:00-08:00 demo start started 0123abc\n", encoding="utf-8")
        self.git_commit_all(self.seed)
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", "master"])

    def worker_subjects(self):
        return self.ok(["git", "-C", self.worker_clone, "log", "--format=%s", "master"]
                       ).splitlines()

    def worker_head(self):
        return self.ok(["git", "-C", self.worker_clone, "rev-parse", "HEAD"])

    def assert_no_rebase_left(self):
        git_dir = self.worker_clone / ".git"
        self.assertFalse((git_dir / "rebase-merge").exists())
        self.assertFalse((git_dir / "rebase-apply").exists())
        self.assertEqual(self.ok(["git", "-C", self.worker_clone, "status", "--porcelain"]), "")

    def test_start_keeps_a_commit_ahead_of_origin_at_a_restart_with_a_progress_file(self):
        # A restart, told by the progress file, with one local commit: the start goes
        # on, and the commit stays, now on top of the status commit.
        self.write_progress()
        self.commit_in(self.worker_clone, "local.md", "local\n", "unpushed work")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.worker_subjects()[:2], ["unpushed work", "status: demo start"])
        self.assertEqual(self.ok(["git", "-C", self.worker_clone, "rev-parse", "HEAD~1"]),
                         self.origin_head())
        self.assertNotIn("unpushed work", self.origin_subjects())

    def test_start_keeps_a_commit_ahead_of_origin_at_a_restart_from_the_status_log(self):
        # No progress file, but the status log on origin holds a start line of the ID:
        # that too is a restart, and the local commit stays.
        self.push_earlier_start_line()
        self.ok(["git", "-C", self.worker_clone, "pull", "-q", "--ff-only"])
        self.commit_in(self.worker_clone, "local.md", "local\n", "unpushed work")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.worker_subjects()[:2], ["unpushed work", "status: demo start"])

    def test_start_of_another_id_refuses_the_local_commit_and_names_it(self):
        # The same clone, with no start line and no progress file of this ID: the commit
        # is not this unit's, so the start refuses and names it by hash and subject.
        self.write_progress()
        self.commit_in(self.worker_clone, "local.md", "local\n", "unpushed work")
        before = self.worker_head()
        prompt = self.home / "ws" / "prompts" / "jig" / "other.md"
        prompt.write_text(self.prompt.read_text(encoding="utf-8").replace("demo", "other"),
                          encoding="utf-8")
        result = self.start(unit="other", prompt=prompt)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("refused: fast-forward:", result.stderr)
        short = self.ok(["git", "-C", self.worker_clone, "rev-parse", "--short", "HEAD"])
        self.assertIn(f"{short} unpushed work", result.stderr)
        self.assertEqual(self.worker_head(), before)
        self.assertNotIn("status: other start", self.origin_subjects())

    def test_start_rebases_a_local_commit_onto_a_new_origin_commit_at_a_restart(self):
        # Both sides moved, with no conflict: the local commit ends on top of the origin
        # commit and of the status commit, and no commit is lost.
        self.write_progress()
        self.commit_in(self.worker_clone, "local.md", "local\n", "unpushed work")
        self.push_from_seed_as("theirs.md", "theirs\n", "origin work")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.worker_subjects()[:3],
                         ["unpushed work", "status: demo start", "origin work"])
        self.assertTrue((self.worker_clone / "local.md").exists())
        self.assert_no_rebase_left()

    def test_start_keeps_a_local_commit_whose_change_origin_already_holds(self):
        # Origin got the same change by another commit. The local commit becomes empty
        # on top of it, and is still kept, so that nothing the unit made is dropped.
        self.write_progress()
        self.commit_in(self.worker_clone, "same.md", "same\n", "unpushed work")
        self.push_from_seed_as("same.md", "same\n", "origin work")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.worker_subjects()[:3],
                         ["unpushed work", "status: demo start", "origin work"])

    def test_start_refuses_a_conflict_names_the_commit_and_leaves_the_clone_as_it_was(self):
        # Both sides changed the same file: the rebase stops, is aborted, and the start
        # refuses with the local commit named; the clone keeps its old HEAD and its commit.
        self.write_progress()
        short = self.commit_in(self.worker_clone, "both.md", "local\n", "unpushed work")
        before = self.worker_head()
        self.push_from_seed_as("both.md", "theirs\n", "origin work")
        result = self.start()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("refused: fast-forward:", result.stderr)
        self.assertIn(f"{short} unpushed work", result.stderr)
        self.assertNotIn("status: demo start", self.origin_subjects())
        self.assertFalse(self.worker_file("claude-args").exists())
        self.assertEqual(self.worker_head(), before)
        self.assertEqual(self.ok(["git", "-C", self.worker_clone, "symbolic-ref", "--short",
                                  "HEAD"]), "master")
        self.assert_no_rebase_left()


class StartRestartLineTest(StartCase):
    """The first message of a restart, and the first-tool file of an earlier start."""

    RESTART = ("RESTART: ~/ws/reviews/jig/demo-progress.md exists. Read it first, go to the "
               "first step not marked done, and read only the files that this step and the "
               "steps after it need. The steps of the progress file are those of the prompt "
               "at the earlier start. This line is not part of the prompt.")

    def reviews(self, name):
        path = self.worker_home / "ws" / "reviews" / "jig" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def test_start_puts_the_restart_line_before_the_prompt_when_a_progress_file_exists(self):
        # A progress file of the ID is there: the first message is the restart line,
        # then the prompt in full, and the prompt file in the worker is the prompt alone.
        self.reviews("demo-progress.md").write_text("- step 1: done\n", encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        prompt = self.prompt.read_text(encoding="utf-8")
        self.assertEqual(self.claude_args()[-1], f"{self.RESTART}\n{prompt.rstrip(chr(10))}")
        copied = self.worker_home / "ws" / "prompts" / "jig" / "demo.md"
        self.assertEqual(copied.read_text(encoding="utf-8"), prompt)

    def test_start_gives_the_prompt_alone_with_no_progress_file(self):
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.claude_args()[-1],
                         self.prompt.read_text(encoding="utf-8").rstrip("\n"))

    def test_start_removes_the_first_tool_file_of_an_earlier_start(self):
        # An earlier start left its first-tool time; this start must not inherit it,
        # or jig wait would count from the old session's first tool call.
        first = self.reviews("demo-first-tool")
        first.write_text("2026-11-29T10:00:00-08:00\n", encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.wait_for(self.worker_file("claude-cwd"))
        self.assertFalse(first.exists())


class StartFolderTrustTest(StartCase):
    """The folders of the section Directories, the approved list, and the trust marks."""

    def setUp(self):
        super().setUp()
        self.clone_folder = self.in_worker("ws/src/jig-dev")
        self.role_dirs = [self.in_worker("ws/prompts/jig"), self.in_worker("ws/reviews/jig"),
                          self.in_worker("ws/src/jig-dev-approved")]

    def push_directories(self, *lines):
        """Approve a kickoff record with these lines in its section Directories."""
        text = "\n".join(["# Kickoff record", "", "## Directories", "", *lines, "",
                          "## Next", ""])
        (self.seed / "specs" / "00-kickoff.md").write_text(text, encoding="utf-8")
        self.git_commit_all(self.seed)
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", "master"])
        self.push_annotated_tag("kickoff-r1")

    def state(self, name=".claude.json"):
        return json.loads(self.worker_file(name).read_text(encoding="utf-8"))

    def trust_lines(self, output):
        return [line for line in output.splitlines() if line.startswith("trust ")]

    def test_start_marks_the_clone_and_each_folder_before_claude_starts(self):
        # No mark is there: each is set before the session starts, with one line each;
        # the product clone, which does not exist, is not passed and gets no mark.
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.given_dirs(), self.role_dirs)
        folders = [self.clone_folder, *self.role_dirs]
        self.assertEqual(self.trust_lines(result.stdout),
                         [f"trust implementer {folder}: trusted" for folder in folders])
        projects = self.state("claude-json-at-start")["projects"]
        self.assertEqual(projects, {folder: {"hasTrustDialogAccepted": True}
                                    for folder in folders})

    def test_start_writes_nothing_when_every_mark_is_there(self):
        marked = {folder: {"hasTrustDialogAccepted": True}
                  for folder in [self.clone_folder, *self.role_dirs]}
        state = self.worker_file(".claude.json")
        state.write_text(json.dumps({"projects": marked}), encoding="utf-8")
        before = state.stat()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.trust_lines(result.stdout), [])
        self.assertNotIn(".claude.json", result.stdout)
        self.assertEqual((state.stat().st_ino, state.stat().st_mtime_ns),
                         (before.st_ino, before.st_mtime_ns))

    def test_start_names_a_file_it_cannot_use_and_starts_all_the_same(self):
        state = self.worker_file(".claude.json")
        state.write_text("{oops", encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        at = lines.index(f"trust implementer {self.clone_folder}: not marked")
        self.assertIn(f"{state} of implementer: it is not JSON", lines[at - 1])
        self.assertEqual(len(self.trust_lines(result.stdout)), 4)
        self.assertEqual(state.read_text(encoding="utf-8"), "{oops")

    def test_start_passes_the_folders_of_its_account_in_the_section(self):
        # The record names an existing folder of the implementer twice, one that does
        # not exist, one of another account and a line jig cannot read (line 6).
        data = self.worker_home / "data"
        data.mkdir()
        self.push_directories(f"implementer: {data}", "implementer: data",
                              f"implementer: {data}/", f"implementer: {self.tmp}/missing",
                              f"specwriter: {self.worker_home}")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.given_dirs(), [*self.role_dirs, str(data)])
        self.assertIn("jig: cannot read line 6 of the section Directories of the kickoff "
                      "record; line ignored", result.stderr)
        self.assertEqual(result.stderr.count("cannot read line"), 1)
        self.assertIn(f"trust implementer {data}: trusted", result.stdout)
        self.assertNotIn("missing", result.stdout)

    def test_start_reads_a_line_of_the_implementer_in_the_home_of_the_second_account(self):
        # IMPL_ACCOUNT names another account first and the account of the prompt
        # second, each with a fixture home. The line "implementer: ~/x" gives the
        # session of the second account x in its own home, not in the home of the first.
        self.push_directories("implementer: ~/x")
        self.write_conf(self.home, IMPL_ACCOUNT="first implementer")
        first = self.tmp / "first"
        database = {"first": str(first), "implementer": str(self.worker_home)}

        def getpwnam(name):
            if name not in database:
                raise KeyError(name)
            return mock.Mock(pw_dir=database[name])

        start = load_start()
        with mock.patch.dict(os.environ, self.base_env(), clear=True), \
                mock.patch("pwd.getpwnam", getpwnam):
            conf = start.worker.read_conf("jig")
            folders = start.session_folders(conf, "jig", "implementer", "impl")
        self.assertIn(str(self.worker_home / "x"), folders)
        self.assertNotIn(str(first / "x"), folders)

    def test_start_refuses_a_folder_outside_the_approved_list_and_starts_nothing(self):
        # The lists give no such folder, so the approved list here lacks the role's
        # reviews folder, which the start would pass.
        real = jig_dirs.approved_list

        def without_reviews(*args, **kwargs):
            return [folder for folder in real(*args, **kwargs) if folder != "~/ws/reviews/jig"]

        start = load_start()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.base_env(), clear=True), \
                mock.patch.object(jig_dirs, "approved_list", without_reviews), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = start.main(["jig", "impl", "demo", str(self.prompt), "--expected", "45"])
        self.assertEqual(code, 1, err.getvalue())
        refusal = [line for line in err.getvalue().splitlines() if "refused:" in line]
        self.assertEqual(refusal, ["jig start: refused: folders: ~/ws/reviews/jig is not in "
                                   "the approved list of the folders of implementer; no "
                                   "session was started"])
        self.assertEqual(self.origin_subjects(), ["fixture"])
        self.assertNotEqual(self.tmux("has-session", "-t", f"={SESSION}").returncode, 0)
        self.assertFalse(self.lock().exists())
        self.assertFalse(self.worker_file("claude-args").exists())
        self.assertFalse(self.worker_file(".claude.json").exists())

    def test_start_refuses_at_the_dialog_of_an_added_folder_and_names_it(self):
        folder = self.in_worker("ws/reviews/jig")
        (self.worker_home / "claude-dialog").write_text(ADDED_DIALOG.format(folder=folder),
                                                        encoding="utf-8")
        result = self.start(settle=LIMIT)
        self.assertEqual(result.returncode, 1, result.stderr)
        refusal = [line for line in result.stderr.splitlines() if "refused: dialog:" in line]
        self.assertEqual(len(refusal), 1)
        self.assertIn(f"the dialog of the added folder {folder},", refusal[0])
        self.assertIn(f"tmux attach -t {SESSION}", refusal[0])
        self.assertEqual(self.tmux("has-session", "-t", f"={SESSION}").returncode, 0)
        self.assertTrue(self.lock().exists())
        self.assertFalse(self.worker_file("claude-answered").exists())


class StartDirectoriesTest(StartCase):
    """The list of the role, as --add-dir."""

    def setUp(self):
        super().setUp()
        self.reference = self.worker_home / "ws" / "ref" / "jig"
        self.approved = self.in_worker("ws/src/jig-dev-approved")
        self.worker_list = [self.in_worker("ws/prompts/jig"), self.in_worker("ws/reviews/jig")]

    def for_session(self, role, account):
        self.replace_in_prompt("jig-impl-demo (implementer,", f"jig-{role}-demo ({account},")
        result = self.start(role=role)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_add_dir_for_the_implementer(self):
        self.reference.mkdir(parents=True)
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(self.given_dirs(), [*self.worker_list, self.approved])

    def test_add_dir_gives_the_product_clone_beside_the_dev_clone_when_it_exists(self):
        # The account has the product clone ~/ws/src/jig beside its -dev clone: the
        # implementer's session gets it, in the order of the list.
        self.git_init(self.worker_home / "ws" / "src" / "jig")
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(self.given_dirs(),
                         [*self.worker_list, self.in_worker("ws/src/jig"), self.approved])

    def test_add_dir_for_the_spec_writer(self):
        self.reference.mkdir(parents=True)
        self.for_session("spec", "specwriter")
        self.assertEqual(self.given_dirs(), [*self.worker_list, str(self.reference)])

    def test_add_dir_for_a_review_in_the_spec_writers_account(self):
        self.reference.mkdir(parents=True)
        self.for_session("rev", "specwriter")
        self.assertEqual(self.given_dirs(), [*self.worker_list, str(self.reference)])

    def test_add_dir_for_a_review_in_the_implementers_account(self):
        self.reference.mkdir(parents=True)
        self.for_session("rev", "implementer")
        self.assertEqual(self.given_dirs(), [*self.worker_list, self.approved])

    def test_add_dir_leaves_out_a_directory_that_does_not_exist(self):
        self.for_session("spec", "specwriter")
        self.assertEqual(self.given_dirs(), self.worker_list)

    def test_add_dir_values_are_the_worker_accounts_not_the_orchestrators(self):
        (self.home / "ws" / "reviews" / "jig").mkdir(parents=True)
        self.assertEqual(self.start().returncode, 0)
        for path in self.given_dirs():
            self.assertTrue(path.startswith(str(self.worker_home) + "/"), path)
            self.assertTrue(os.path.isdir(path), path)

    def test_add_dir_lists_of_the_module_are_the_lists_of_the_spec(self):
        # Every worker role gets the product clone beside the -dev clone; the
        # orchestrator, who reads no product, does not.
        shared = ["~/ws/prompts/p", "~/ws/reviews/p"]
        worker_list = [*shared, "~/ws/src/p"]
        approved = "~/ws/src/p-dev-approved"
        self.assertEqual(jig_dirs.of_role("spec", "p"), [*worker_list, "~/ws/ref/p"])
        self.assertEqual(jig_dirs.of_role("impl", "p"), [*worker_list, approved])
        self.assertEqual(jig_dirs.of_role("rev", "p"), [*worker_list, approved])
        self.assertEqual(jig_dirs.of_role("orch", "p"),
                         [*shared, "/srv/jig/in/p", "/srv/jig/out/p", "/srv/jig/blocks/p"])
        self.assertEqual(jig_dirs.of_role("other", "p"), [])

    def test_add_dir_keeps_the_prompt_unchanged_through_jig_start(self):
        text = self.prompt.read_text(encoding="utf-8")
        self.prompt.write_text(text.replace("PREMISE CHECK:", TRICKY_PROMPT + "PREMISE CHECK:", 1),
                               encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.given_dirs(), [*self.worker_list, self.approved])
        self.assertEqual(self.claude_args()[-5:],
                         ["--model", "claude-opus-5-5", "--name", SESSION,
                          self.prompt.read_text(encoding="utf-8").rstrip("\n")])
        self.assertFalse((self.worker_clone / "injected").exists())

    def test_add_dir_worker_alone_passes_only_what_it_is_given(self):
        result = self.worker_alone("--approved-tag", "spec-p0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.given_dirs(), [])


class StartGroupTest(StartCase):
    """The session's group, from a tmux server that may not hold it."""

    def setUp(self):
        super().setUp()
        self.tricky = self.tmp / "tricky.md"
        self.tricky.write_text(TRICKY_PROMPT, encoding="utf-8")
        self.tee = self.worker_home / "ws" / "reviews" / "jig" / "out" / "demo.txt"

    def own_group(self):
        return grp.getgrgid(pwd.getpwuid(os.getuid()).pw_gid).gr_name

    def group_of_others(self):
        entry = pwd.getpwuid(os.getuid())
        own = os.getgrouplist(entry.pw_name, entry.pw_gid)
        for group in grp.getgrall():
            if group.gr_gid not in own:
                return group.gr_name
        return self.skipTest("this account is a member of every group")

    def start_with_group(self, group, *extra, settle=SHORT_SETTLE):
        return run([sys.executable, "-c", WORKER_WITH_GROUP, WORKER, group, "jig", "impl", "demo",
                    self.tricky, "--account", "implementer", "--expected", "45",
                    "--model", "claude-haiku-5-5", "--approved-tag", "spec-p0", *extra],
                   env=self.base_env(HOME=str(self.worker_home), JIG_START_SETTLE=str(settle)))

    def assert_session_ran_with_the_prompt_unchanged(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.wait_for(self.worker_file("claude-cwd"))
        args = self.worker_file("claude-args").read_text(encoding="utf-8").split("\0")[:-1]
        self.assertEqual(args, ["--model", "claude-haiku-5-5", "--name", SESSION,
                                TRICKY_PROMPT.rstrip("\n")])
        self.assertEqual(self.worker_file("claude-cwd").read_text(encoding="utf-8").strip(),
                         str(self.worker_clone))
        self.wait_for(self.tee, "double claude output")
        self.assertFalse((self.worker_clone / "injected").exists())

    def test_start_runs_the_session_through_sg_for_a_member(self):
        self.script("sg", SG_DOUBLE)
        group = self.own_group()
        self.assert_session_ran_with_the_prompt_unchanged(self.start_with_group(group))
        given = self.worker_file("sg-args").read_text(encoding="utf-8").split("\0")[:-1]
        self.assertEqual(given[:2], [group, "-c"])
        self.assertEqual(len(given), 3)
        self.assertTrue(self.lock().exists())

    def test_start_keeps_the_prompt_and_a_directory_with_quotes_through_sg(self):
        self.script("sg", SG_DOUBLE)
        odd = "dir with 'single' \"double\" $HOME $(touch injected) `touch injected`"
        (self.worker_home / odd).mkdir()
        result = self.start_with_group(self.own_group(), "--add-dir", f"~/{odd}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.wait_for(self.worker_file("claude-cwd"))
        args = self.worker_file("claude-args").read_text(encoding="utf-8").split("\0")[:-1]
        self.assertEqual(args, ["--add-dir", str(self.worker_home / odd),
                                "--model", "claude-haiku-5-5", "--name", SESSION,
                                TRICKY_PROMPT.rstrip("\n")])
        self.assertFalse((self.worker_clone / "injected").exists())

    def test_start_runs_the_session_without_sg_when_the_group_does_not_exist(self):
        self.script("sg", SG_DOUBLE)
        self.assert_session_ran_with_the_prompt_unchanged(self.start_with_group("jig-no-group"))
        self.assertFalse(self.worker_file("sg-args").exists())
        self.assertTrue(self.lock().exists())

    def test_start_runs_the_session_without_sg_for_a_group_of_others(self):
        self.script("sg", SG_DOUBLE)
        group = self.group_of_others()
        self.assert_session_ran_with_the_prompt_unchanged(self.start_with_group(group))
        self.assertFalse(self.worker_file("sg-args").exists())

    def test_start_keeps_the_prompt_through_the_real_sg(self):
        if not shutil.which("sg"):
            self.skipTest("this machine has no sg")
        self.assert_session_ran_with_the_prompt_unchanged(self.start_with_group(self.own_group()))

    def test_start_through_sg_names_the_trust_dialog(self):
        self.script("sg", SG_DOUBLE)
        (self.worker_home / "claude-dialog").write_text(DIALOG, encoding="utf-8")
        result = self.start_with_group(self.own_group(), settle=LIMIT)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("folder-trust dialog", result.stderr)
        self.assertTrue(self.lock().exists())

    def test_start_names_the_group_in_one_constant(self):
        text = WORKER.read_text(encoding="utf-8")
        self.assertEqual(text.count('"jig"'), 1)
        self.assertRegex(text, r'(?m)^SESSION_GROUP = "jig"$')


class StartWorkerAloneTest(StartCase):
    def test_start_worker_runs_alone_with_a_one_line_prompt(self):
        prompt = self.tmp / "one-line.md"
        prompt.write_text("say OK, then stop\n", encoding="utf-8")
        result = self.worker_alone("--approved-tag", "spec-p0", prompt=prompt)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.worker_file("ssh-targets").exists())
        args = self.claude_args()
        self.assertEqual(args, ["--model", "claude-haiku-5-5", "--name", SESSION,
                                "say OK, then stop"])
        self.assertEqual((self.worker_home / "ws" / "prompts" / "jig" / "demo.md")
                         .read_text(encoding="utf-8"), "say OK, then stop\n")
        self.assertEqual(self.origin_subjects(), ["fixture"])

    def test_start_worker_copies_an_inbox_when_alone(self):
        inbox = self.prompt.parent / "demo"
        inbox.mkdir()
        (inbox / "note.txt").write_text("for the unit\n", encoding="utf-8")
        self.assertEqual(self.worker_alone("--approved-tag", "spec-p0").returncode, 0)
        self.assertTrue((self.worker_home / "ws/prompts/jig/demo/note.txt").is_file())

    def test_start_worker_refuses_its_own_preconditions_alone(self):
        (self.worker_clone / "stray.txt").write_text("stray\n", encoding="utf-8")
        result = self.worker_alone("--approved-tag", "spec-p0")
        self.assert_refused(result, "clean")
        self.assertFalse(self.lock().exists())

    def test_start_worker_refuses_a_role_of_another_account(self):
        result = self.worker_alone("--approved-tag", "spec-p0", role="spec")
        self.assertEqual(result.returncode, 1)
        self.assertIn("refused: account:", result.stderr)

    def test_start_worker_refuses_an_implementer_unit_without_a_tag(self):
        self.assert_refused(self.worker_alone(), "tag")

    def test_start_worker_uses_only_the_standard_library(self):
        for line in WORKER.read_text(encoding="utf-8").splitlines():
            if line.startswith(("import ", "from ")):
                self.assertIn(line.split()[1].split(".")[0], sys.stdlib_module_names, line)

    def test_start_worker_agrees_with_start_on_the_spec_tag_form(self):
        # The worker keeps its own copy of the form, because it cannot import jig start.
        # jig start loads the worker as a module, which gives both values here.
        start = load_start()
        self.assertEqual(start.worker.SPEC_FORM, start.SPEC_FORM)
        self.assertEqual(start.worker.KICKOFF_FORM, start.KICKOFF_FORM)

    def test_start_worker_agrees_with_the_shared_id_module(self):
        for unit in ("demo", "p0st0", "abcdef", "abcdefg", "Demo", "a-b", "a/b", "../x", ""):
            result = run([WORKER, "jig", "impl", unit, "prompt", "--stage", "check"],
                         env=self.base_env(HOME=str(self.worker_home)))
            self.assertEqual(result.returncode == 2, not record_ids.is_unit_id(unit), unit)


STATE_TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}:[0-9]{2}"
UNIT_STATE = ROOT / "lib" / "jig_unit_state.py"


class StartUnitStateTest(StartCase):
    """The state file of a unit, the hooks that write it, and the check of the hooks."""

    def state(self):
        return self.worker_home / "ws" / "reviews" / "jig" / "demo-state"

    def drop_hooks(self, *events):
        settings = json.loads(self.settings_path().read_text(encoding="utf-8"))
        for event in events:
            del settings["hooks"][event]
        self.settings_path().write_text(json.dumps(settings), encoding="utf-8")

    def hook(self, word, state, hook_input="{}"):
        env = self.env()
        if state is not None:
            env["JIG_UNIT_STATE"] = str(state)
        return subprocess.run(["python3", "-I", UNIT_STATE, word], input=hook_input, env=env,
                              capture_output=True, text=True, check=False)

    def test_start_writes_starting_in_place_of_an_old_state_file_and_passes_its_path(self):
        # A state file of an earlier start of the unit holds idle. Claude Code must
        # start with the path in JIG_UNIT_STATE, and the file must then hold only
        # the starting line with the time of this start.
        self.state().parent.mkdir(parents=True, exist_ok=True)
        self.state().write_text("idle 2026-11-29T10:00:00-08:00\n", encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.wait_for(self.worker_file("claude-cwd"))
        self.assertEqual(self.worker_file("claude-unit-state").read_text(encoding="utf-8"),
                         str(self.state()))
        at_start = self.worker_file("state-at-start").read_text(encoding="utf-8")
        self.assertRegex(at_start, rf"\Astarting {STATE_TIME}\n\Z")

    def test_start_refuses_settings_without_some_hooks_and_names_each_missing_event(self):
        # Two of jig's hooks are gone from the worker's settings. The start must be
        # refused with the kind settings, name those two events and the jig upgrade
        # that writes them, and take no lock and write no state file.
        self.drop_hooks("Stop", "PermissionRequest")
        result = self.start()
        self.assert_refused(result, "settings")
        self.assertIn("Stop, PermissionRequest", result.stderr)
        self.assertNotIn("PreToolUse", result.stderr)
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertIn(f"jig upgrade jig {version} writes them", result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)
        self.assertFalse(self.lock().exists())
        self.assertFalse(self.state().exists())

    def test_start_refuses_an_account_with_no_settings_and_names_every_event(self):
        # The worker account has no settings file at all: every hook is missing.
        self.settings_path().unlink()
        result = self.start()
        self.assert_refused(result, "settings")
        events = ", ".join(event for event, _matcher, _word in jig_unit_state.HOOKS)
        self.assertIn(events, result.stderr)
        self.assertFalse(self.lock().exists())

    def test_start_refuses_a_hook_of_jig_with_the_word_of_another_event(self):
        # The Stop entry runs the word model, so the session would never show idle.
        settings = json.loads(self.settings_path().read_text(encoding="utf-8"))
        handler = settings["hooks"]["Stop"][0]["hooks"][0]
        handler["command"] = handler["command"].replace(" idle", " model")
        self.settings_path().write_text(json.dumps(settings), encoding="utf-8")
        result = self.start()
        self.assert_refused(result, "settings")
        self.assertIn("for Stop;", result.stderr)

    def test_hooks_of_the_settings_run_this_file_with_the_word_of_each_event(self):
        # The hooks name the installed jig, a time limit of 10 seconds, and the
        # matcher of every tool for the tool events. Stop has two entries: the state
        # line, and the guard of an orchestrator turn that ends with no watcher.
        settings = jig_unit_state.with_hooks({})
        command = "python3 -I /opt/jig/current/lib/jig_unit_state.py"
        expected = {"PreToolUse": [("*", "tool")], "PostToolUse": [("*", "model")],
                    "PostToolUseFailure": [("*", "model")],
                    "UserPromptSubmit": [(None, "model")],
                    "Stop": [(None, "idle"), (None, "guard")],
                    "StopFailure": [(None, "idle")], "PermissionRequest": [("*", "dialog")]}
        self.assertEqual(set(settings["hooks"]), set(expected))
        for event, entries in expected.items():
            groups = settings["hooks"][event]
            self.assertEqual(len(groups), len(entries), event)
            for group, (matcher, word) in zip(groups, entries):
                self.assertEqual(group.get("matcher"), matcher, event)
                self.assertEqual(group["hooks"], [{"type": "command",
                                                   "command": f"{command} {word}",
                                                   "timeout": 10}], event)
        self.assertEqual(jig_unit_state.missing_hooks(settings), [])

    def test_hook_writes_the_line_of_each_word_and_prints_nothing(self):
        # Each word replaces the line with its own; the question tool counts as a
        # dialog, and a tool name with white space keeps no white space.
        state = self.tmp / "unit-state"
        cases = (("tool", '{"tool_name": "Bash"}', rf"busy Bash {STATE_TIME}"),
                 ("tool", '{"tool_name": "AskUserQuestion"}', rf"dialog {STATE_TIME}"),
                 ("tool", '{"tool_name": "my tool"}', rf"busy mytool {STATE_TIME}"),
                 ("tool", "not json", rf"busy unknown {STATE_TIME}"),
                 ("model", "{}", rf"busy model {STATE_TIME}"),
                 ("idle", "{}", rf"idle {STATE_TIME}"),
                 ("dialog", "{}", rf"dialog {STATE_TIME}"))
        for word, hook_input, line in cases:
            result = self.hook(word, state, hook_input)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
            self.assertRegex(state.read_text(encoding="utf-8"), rf"\A{line}\n\Z", word)

    def assert_end_of_turn_writes(self, line, hook_input):
        """Run the hook of the end of a turn over an old busy line and expect the new line.

        The old line is busy, so a hook that fails and writes nothing is seen: the file
        then keeps the old line, which names the tool Bash and an old time.
        """
        state = self.tmp / "unit-state"
        state.write_text("busy Bash 2026-11-30T09:00:00-08:00\n", encoding="utf-8")
        result = self.hook("idle", state, hook_input)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertRegex(state.read_text(encoding="utf-8"), rf"\A{line} {STATE_TIME}\n\Z")

    def test_hook_writes_busy_when_a_turn_ends_while_a_background_task_runs(self):
        # The unit ended its turn to wait for a helper agent or a shell command, or for
        # the one of two tasks that still runs: it is at work, so the line is busy.
        helper = {"id": "a1", "type": "subagent", "status": "running"}
        command = {"id": "b1", "type": "shell", "status": "running"}
        ended = {"id": "c1", "type": "subagent", "status": "completed"}
        for tasks in ([helper], [command], [ended, command]):
            with self.subTest(tasks=tasks):
                self.assert_end_of_turn_writes("busy background", json.dumps(
                    {"hook_event_name": "Stop", "background_tasks": tasks}))

    def test_hook_writes_idle_when_a_turn_ends_and_no_background_task_runs(self):
        # Only an ended task, an empty list, no list at all, or a value that is not a
        # list, also when it looks like a running task: nothing that the unit waits for.
        running = {"id": "a1", "type": "subagent", "status": "running"}
        for fields in ({"background_tasks": [dict(running, status="completed")]},
                       {"background_tasks": []}, {}, {"background_tasks": running},
                       {"background_tasks": "running"}, {"background_tasks": 1}):
            with self.subTest(fields=fields):
                self.assert_end_of_turn_writes("idle", json.dumps(
                    {"hook_event_name": "Stop", **fields}))

    def test_hook_writes_idle_after_an_api_error_also_while_a_background_task_runs(self):
        # The turn ended at an API error, so the unit stopped in the middle of its work,
        # and the running helper agent does not make it busy.
        self.assert_end_of_turn_writes("idle", json.dumps(
            {"hook_event_name": "StopFailure", "background_tasks": [
                {"id": "a1", "type": "subagent", "status": "running"}]}))

    def test_hook_writes_idle_at_the_end_of_a_turn_for_an_input_it_cannot_read(self):
        # No JSON, JSON that is no object, lists nested deeper than the JSON reader goes,
        # and a task that is no object. An error in the hook would keep the old busy
        # line, and jig wait would see the stopped unit only at its timeout.
        for hook_input in ("not json", '["running"]', "[" * 100000,
                           '{"hook_event_name": "Stop", "background_tasks": ["running"]}'):
            with self.subTest(hook_input=hook_input[:80]):
                self.assert_end_of_turn_writes("idle", hook_input)

    def test_hook_replaces_the_file_by_a_rename_and_leaves_no_scratch_file(self):
        # A reader that holds the old file keeps the old line whole; the folder
        # holds only the state file afterwards.
        folder = self.tmp / "states"
        folder.mkdir()
        state = folder / "demo-state"
        state.write_text("starting 2026-11-30T09:00:00-08:00\n", encoding="utf-8")
        with open(state, encoding="utf-8") as old:
            self.assertEqual(self.hook("idle", state).returncode, 0)
            self.assertEqual(old.read(), "starting 2026-11-30T09:00:00-08:00\n")
        self.assertRegex(state.read_text(encoding="utf-8"), rf"\Aidle {STATE_TIME}\n\Z")
        self.assertEqual(os.listdir(folder), ["demo-state"])

    def test_hook_writes_nothing_without_the_variable(self):
        # A session that jig start did not start has no JIG_UNIT_STATE: no file
        # appears, not even in the folder the hook runs in.
        folder = self.tmp / "elsewhere"
        folder.mkdir()
        result = subprocess.run(["python3", "-I", UNIT_STATE, "tool"], input="{}",
                                env={k: v for k, v in self.env().items()
                                     if k != "JIG_UNIT_STATE"},
                                cwd=folder, capture_output=True, text=True, check=False)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(os.listdir(folder), [])

    def test_hook_exits_0_and_prints_nothing_when_it_cannot_write(self):
        # The folder of the state file is gone, and an unknown word comes too: a
        # failing hook at the start of a tool call would block the call.
        for word in ("tool", "idle", "other"):
            result = self.hook(word, self.tmp / "gone" / "demo-state")
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertFalse((self.tmp / "gone").exists())

    def test_unit_state_module_uses_only_the_standard_library(self):
        for line in UNIT_STATE.read_text(encoding="utf-8").splitlines():
            if line.startswith(("import ", "from ")):
                self.assertIn(line.split()[1].split(".")[0], sys.stdlib_module_names, line)


class StartConfTest(StartCase):
    def test_start_conf_template_holds_the_keys_of_the_spec(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        for key in ("REPO", "BRANCH", "JIG_VERSION", "ORCH_ACCOUNT", "SPEC_ACCOUNT",
                    "IMPL_ACCOUNT", "REV_ACCOUNT"):
            self.assertRegex(text, rf"(?m)^{key}=")

    def test_start_runs_from_a_conf_with_no_pin(self):
        conf = (self.home / ".config" / "jig" / "jig.conf").read_text(encoding="utf-8")
        self.assertNotIn("JIG_VERSION=", conf)
        result = run([JIG, "which", "jig"], env=self.base_env())
        self.assertEqual(result.returncode, 0, result.stderr)


class StartHookTest(StartCase):
    """The worker's -dev clone has a product clone beside it, and origin may hold the row terms."""

    def setUp(self):
        super().setUp()
        self.set_terms_row(True)
        self.ok(["git", "-C", self.worker_clone, "pull", "-q", "--ff-only", "origin", "master"])
        self.product = self.git_init(self.worker_clone.parent / "jig")
        (self.product / "README").write_text("the product\n", encoding="utf-8")
        self.git_commit_all(self.product)

    def set_terms_row(self, present):
        """Push a checks.tsv with or without the row terms to origin."""
        rows = ["name\tcommand\taccount\tcap_seconds", "make-check\tmake check\timplementer\t60"]
        if present:
            rows.append("terms\tjig terms check jig\timplementer\t60")
        (self.seed / "checks.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        self.git_commit_all(self.seed)
        self.ok(["git", "-C", self.seed, "push", "-q", "origin", "master"])

    def use_hooks_path(self):
        self.ok(["git", "-C", self.product, "config", "--local", "core.hooksPath", "hooks"])
        return self.product / "hooks" / "pre-commit"

    def default_hook(self):
        return self.product / ".git" / "hooks" / "pre-commit"

    def exclude_lines(self):
        exclude = self.product / ".git" / "info" / "exclude"
        return exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []

    def assert_jigs_hook(self, path):
        self.assertEqual(path.read_bytes(), HOOK.read_bytes())
        self.assertTrue(os.access(path, os.X_OK))

    def assert_jigs_msg_hook(self, path):
        self.assertEqual(path.read_text(encoding="utf-8"), MSG_HOOK_TEXT)
        self.assertTrue(os.access(path, os.X_OK))

    def test_start_installs_the_hook_where_git_looks_for_it(self):
        # No hook yet, no hooks path, and the row on origin: jig start writes jig's hook
        # into the git directory, so it needs no exclude line.
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_jigs_hook(self.default_hook())
        self.assertNotIn("/hooks/pre-commit", self.exclude_lines())
        # The commit-msg hook, with no other hook there, goes beside it the same way.
        self.assert_jigs_msg_hook(self.product / ".git" / "hooks" / "commit-msg")
        self.assertNotIn("/hooks/commit-msg", self.exclude_lines())

    def test_start_installs_the_hook_at_the_hooks_path_and_excludes_it(self):
        # With core.hooksPath, git looks in the work tree: the hook goes there, its path
        # goes into the exclude file once, and the product clone stays clean.
        hook = self.use_hooks_path()
        self.assertEqual(self.start().returncode, 0)
        self.assert_jigs_hook(hook)
        self.assert_jigs_msg_hook(self.product / "hooks" / "commit-msg")
        self.assertFalse(self.default_hook().exists())
        self.assertEqual(self.exclude_lines().count("/hooks/pre-commit"), 1)
        self.assertEqual(self.exclude_lines().count("/hooks/commit-msg"), 1)
        self.assertEqual(self.ok(["git", "-C", self.product, "status", "--porcelain"]), "")

    def test_start_keeps_another_commit_msg_hook_and_starts(self):
        # The project keeps its own commit-msg hook, untracked, where git looks: jig
        # start does not refuse, leaves that file as it is and adds no exclude line for
        # it, and still installs the pre-commit hook.
        hook = self.use_hooks_path()
        hook.parent.mkdir()
        own = self.product / "hooks" / "commit-msg"
        own.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(own.read_text(encoding="utf-8"), "#!/bin/sh\nexit 0\n")
        self.assert_jigs_hook(hook)
        self.assertNotIn("/hooks/commit-msg", self.exclude_lines())

    def test_start_replaces_an_older_hook_with_the_marker(self):
        hook = self.use_hooks_path()
        hook.parent.mkdir()
        hook.write_text("#!/bin/sh\n# jig pre-commit hook\nexit 0\n", encoding="utf-8")
        self.assertEqual(self.start().returncode, 0)
        self.assert_jigs_hook(hook)

    def test_start_refuses_another_hook_and_changes_nothing(self):
        # A hook without the marker is the project's own: the check stage names it and
        # stops, before the start line, the lock and the session.
        hook = self.default_hook()
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        result = self.start()
        self.assert_refused(result, "hook")
        self.assertIn(str(hook), result.stderr)
        self.assertFalse(self.lock().exists())
        self.assertEqual(hook.read_text(encoding="utf-8"), "#!/bin/sh\nexit 0\n")

    def test_start_refuses_another_hook_also_without_the_row(self):
        self.set_terms_row(False)
        hook = self.use_hooks_path()
        hook.parent.mkdir()
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        result = self.start()
        self.assert_refused(result, "hook")
        self.assertIn(str(hook), result.stderr)
        self.assertFalse(self.lock().exists())
        self.assertTrue(hook.exists())

    def shared_hooks_path(self):
        """Point core.hooksPath of the product clone at a directory outside the clone."""
        shared = self.tmp / "shared-hooks"
        self.ok(["git", "-C", self.product, "config", "--local", "core.hooksPath",
                 str(shared)])
        return shared

    def test_start_refuses_a_hook_path_outside_the_clone_and_writes_nothing(self):
        # The hooks path is an absolute directory that other repositories could share.
        # The check stage names that path and stops, before the lock and the session,
        # and nothing is written there or into the clone's own hook place.
        shared = self.shared_hooks_path()
        result = self.start()
        self.assert_refused(result, "hook")
        self.assertIn(str(shared / "pre-commit"), result.stderr)
        self.assertFalse(self.lock().exists())
        self.assertFalse(shared.exists())
        self.assertFalse(self.default_hook().exists())
        self.assertEqual(self.exclude_lines().count("/hooks/pre-commit"), 0)

    def test_start_refuses_a_hook_path_outside_the_clone_also_without_the_row(self):
        # With no row terms the launch would write no hook, but the check stage still
        # refuses the outside path at every start, as it refuses another hook.
        self.set_terms_row(False)
        shared = self.shared_hooks_path()
        shared.mkdir()
        result = self.start()
        self.assert_refused(result, "hook")
        self.assertIn(str(shared / "pre-commit"), result.stderr)
        self.assertFalse(self.lock().exists())
        self.assertEqual(list(shared.iterdir()), [])

    def exclude_bytes(self):
        exclude = self.product / ".git" / "info" / "exclude"
        return exclude.read_bytes() if exclude.exists() else None

    def test_start_leaves_a_hook_path_that_the_product_tracks(self):
        # The product keeps its own pre-commit hook in its tree: jig start neither
        # refuses it nor writes over it, and the exclude file stays byte for byte.
        hook = self.use_hooks_path()
        hook.parent.mkdir()
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        hook.chmod(0o755)
        self.git_commit_all(self.product)
        exclude = self.exclude_bytes()
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(hook.read_text(encoding="utf-8"), "#!/bin/sh\nexit 0\n")
        # The commit-msg hook is not tracked, so it goes in, with its one exclude line.
        self.assertEqual(self.exclude_bytes(), exclude + b"/hooks/commit-msg\n")

    def test_start_keeps_a_tracked_hook_with_the_marker_on_a_line_without_the_row(self):
        # jig's own product tracks jig's hook, marker included. On a line whose
        # checks.tsv has no row terms, jig start would remove its hook, but this file
        # belongs to the product: it stays, the exclude file stays, and the start runs.
        self.set_terms_row(False)
        hook = self.use_hooks_path()
        hook.parent.mkdir()
        shutil.copy2(HOOK, hook)
        self.git_commit_all(self.product)
        exclude = self.exclude_bytes()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_jigs_hook(hook)
        self.assertEqual(self.exclude_bytes(), exclude)
        self.assertEqual(self.ok(["git", "-C", self.product, "status", "--porcelain"]), "")

    def track_marked_msg_hook(self):
        """Commit a hooks/commit-msg that carries jig's marker on its second line and
        the product's own lines below it, with core.hooksPath at hooks."""
        self.use_hooks_path().parent.mkdir()
        hook = self.product / "hooks" / "commit-msg"
        hook.write_text("#!/bin/sh\n# jig commit-msg hook\n# kept by the product\nexit 0\n",
                        encoding="utf-8")
        hook.chmod(0o755)
        self.git_commit_all(self.product)
        return hook

    def assert_tracked_msg_hook_kept(self, hook, text):
        self.assertEqual(hook.read_bytes(), text)
        self.assertNotIn("/hooks/commit-msg", self.exclude_lines())
        self.assertEqual(self.ok(["git", "-C", self.product, "status", "--porcelain"]), "")

    def test_start_keeps_a_tracked_commit_msg_hook_with_the_marker_on_a_line_with_the_row(self):
        # The product tracks a commit-msg hook whose second line is jig's marker. The
        # marker alone would let jig start write its own hook there; the file belongs
        # to the product, so it stays byte for byte, with no exclude line for it.
        hook = self.track_marked_msg_hook()
        text = hook.read_bytes()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_tracked_msg_hook_kept(hook, text)

    def test_start_keeps_a_tracked_commit_msg_hook_with_the_marker_on_a_line_without_the_row(self):
        # The same tracked file on a line with no row terms: jig start would remove a
        # hook with the marker there, but it leaves the product's file in place.
        self.set_terms_row(False)
        hook = self.track_marked_msg_hook()
        text = hook.read_bytes()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_tracked_msg_hook_kept(hook, text)

    def track_hooks_dir(self):
        """Commit a file under hooks/ other than pre-commit, as a product with its own
        hooks directory has, and set no core.hooksPath."""
        (self.product / "hooks").mkdir()
        (self.product / "hooks" / "commit-msg").write_text("#!/bin/sh\nexit 0\n",
                                                           encoding="utf-8")
        self.git_commit_all(self.product)
        return self.product / "hooks" / "pre-commit"

    def hooks_path(self, *scope):
        result = run(["git", "-C", self.product, "config", *scope, "core.hooksPath"],
                     env=self.base_env(HOME=str(self.worker_home)))
        return result.stdout.strip() if result.returncode == 0 else None

    def test_start_sets_the_hooks_path_of_a_product_that_tracks_hooks(self):
        # The product tracks hooks/ and nothing sets core.hooksPath: jig start sets it
        # to hooks, so the hook goes where git looks after the product's first make
        # check, with its exclude line, and nothing goes into .git/hooks.
        hook = self.track_hooks_dir()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.hooks_path("--local"), "hooks")
        self.assert_jigs_hook(hook)
        self.assertFalse(self.default_hook().exists())
        self.assertEqual(self.exclude_lines().count("/hooks/pre-commit"), 1)
        # The product tracks its own hooks/commit-msg: it stays, with no exclude line.
        self.assertEqual((self.product / "hooks" / "commit-msg").read_text(encoding="utf-8"),
                         "#!/bin/sh\nexit 0\n")
        self.assertNotIn("/hooks/commit-msg", self.exclude_lines())

    def test_start_keeps_a_hooks_path_that_is_already_set(self):
        # The product tracks hooks/, but the clone names another hooks directory: jig
        # start keeps that value and installs the hook there.
        self.track_hooks_dir()
        self.ok(["git", "-C", self.product, "config", "--local", "core.hooksPath",
                 "githooks"])
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.hooks_path("--local"), "githooks")
        self.assert_jigs_hook(self.product / "githooks" / "pre-commit")
        self.assertFalse((self.product / "hooks" / "pre-commit").exists())

    def test_start_keeps_a_global_hooks_path_outside_the_clone_and_refuses(self):
        # The worker's global git config names an absolute hooks directory. That is a
        # value, so jig start sets no local one, and the check stage refuses the path
        # outside the clone before the lock, writing nothing there.
        self.track_hooks_dir()
        shared = self.tmp / "shared-hooks"
        (self.worker_home / ".gitconfig").write_text(
            f"[core]\n\thooksPath = {shared}\n", encoding="utf-8")
        result = self.start()
        self.assert_refused(result, "hook")
        self.assertIn(str(shared / "pre-commit"), result.stderr)
        self.assertIsNone(self.hooks_path("--local"))
        self.assertFalse(self.lock().exists())
        self.assertFalse(shared.exists())

    def test_start_sets_the_hooks_path_and_then_refuses_another_hook_there(self):
        # After jig start sets core.hooksPath, the hook path is hooks/pre-commit, where
        # an untracked hook without the marker waits. The check stage refuses it,
        # before the start line and the lock, and leaves the file. The value stays
        # set: it is the one the product's own make check would set anyway.
        hook = self.track_hooks_dir()
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        subjects = self.origin_subjects()
        result = self.start()
        self.assert_refused(result, "hook")
        self.assertIn(str(hook), result.stderr)
        self.assertFalse(self.lock().exists())
        self.assertEqual(self.origin_subjects(), subjects)
        self.assertEqual(hook.read_text(encoding="utf-8"), "#!/bin/sh\nexit 0\n")
        self.assertEqual(self.hooks_path("--local"), "hooks")

    def test_start_removes_its_hook_without_the_row_and_keeps_the_exclude_line(self):
        # A line of the -dev repo without the term check: jig's hook goes, so that the
        # unit can commit, and the exclude line from an earlier install stays.
        # jig's commit-msg hook goes the same way.
        self.set_terms_row(False)
        hook = self.use_hooks_path()
        hook.parent.mkdir()
        shutil.copy2(HOOK, hook)
        message_hook = self.product / "hooks" / "commit-msg"
        message_hook.write_text(MSG_HOOK_TEXT, encoding="utf-8")
        exclude = self.product / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text("/hooks/pre-commit\n/hooks/commit-msg\n", encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(hook.exists())
        self.assertFalse(message_hook.exists())
        self.assertEqual(self.exclude_lines(), ["/hooks/pre-commit", "/hooks/commit-msg"])

    def test_start_worker_alone_installs_the_hook_beside_it(self):
        # Run alone from a jig tree, the worker takes the hook of that tree.
        result = self.worker_alone("--approved-tag", "spec-p0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_jigs_hook(self.default_hook())

    def test_start_installs_the_hook_in_the_product_clone_beside_and_not_inside(self):
        # The account has the product clone beside the -dev clone and a leftover copy
        # inside it, which the -dev clone ignores: jig start installs the hook in the
        # clone beside it, and leaves the copy without one.
        leftover = self.git_init(self.worker_clone / "jig")
        with open(self.worker_clone / ".git" / "info" / "exclude", "a", encoding="utf-8") \
                as stream:
            stream.write("/jig/\n")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_jigs_hook(self.default_hook())
        self.assertFalse((leftover / ".git" / "hooks" / "pre-commit").exists())


if __name__ == "__main__":
    unittest.main()
