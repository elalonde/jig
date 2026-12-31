"""jig add-account: a fixture project in a temporary root, with fixture account homes.

The accounts are reached through an ssh double that runs each command in the fixture
home of its account, as in the tests of jig new. The double can also fail for one
account, at every command or only at the commands that hold a given text.
"""

import hashlib
import os
import shutil
import stat
import unittest

from tests.support import ROOT, run
from tests.test_jig_new import (BLOCK_STUBS, FIXTURE_TOKEN, GITHUB, HOST, INSTALLED_PUSH,
                                JIG_STATUS_LINE, ORCH, OWNER, PLACEHOLDER, JigNewCase,
                                assert_no_token_text, run_token_step, token_fixture)
from tests.units_support import SSH_DOUBLE

TOOL = ROOT / "libexec" / "jig-add-account"
PROJECT = "p1"
BRANCH = "0.4"
VERSION = "0.10.29"
# The file fails-<account> of the fake folder makes the double fail for that account
# at each command that holds its text; an empty file makes it fail at every command.
FAILING_SSH = SSH_DOUBLE.replace(
    '[ -f "$FAKE/ssh-fails" ] && exit 255\n',
    '[ -f "$FAKE/ssh-fails" ] && exit 255\n'
    'if [ -f "$FAKE/fails-$account" ] && '
    '[[ "$2" == *"$(cat "$FAKE/fails-$account")"* ]]; then exit 255; fi\n')
# The text of the command of step 4 in an account, and of no other command.
CONF_STEP_WORDS = f"python3 -I - {PROJECT} ib"


def conf_lines(impl, rev, extra=""):
    return (f"# the conf file of a fixture project\nREPO=~/ws/src/{PROJECT}-dev\n"
            f"BRANCH={BRANCH}\nJIG_VERSION={VERSION}\nORCH_ACCOUNT={ORCH}\n"
            f"SPEC_ACCOUNT=specwriter\nIMPL_ACCOUNT={impl}\nREV_ACCOUNT={rev}\n{extra}")


class JigAddAccountCase(JigNewCase):
    """A project p1 with the orchestrator, specwriter and ia, and a home for ib."""

    def setUp(self):
        super().setUp()
        self.ssh.write_text(FAILING_SSH, encoding="utf-8")
        # The double logs each call in this file. It exists from the start, so that a
        # call changes no time of its folder, which a refusal must leave as it was.
        (self.fake / "ssh-targets").touch()
        for account in ("ia", "ib"):
            self.account(account).mkdir()
        (self.srv / "blocks" / PROJECT).mkdir()
        # Only the orchestrator's file has an optional key, which the new account's
        # file must not get.
        self.before = {}
        for name, home in self.holders(new=False).items():
            extra = "SCRATCH_DIR=/var/tmp/p1\n" if name == ORCH else ""
            path = home / ".config/jig" / f"{PROJECT}.conf"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(conf_lines("ia", "specwriter ia", extra), encoding="utf-8")
            self.before[name] = path.read_text(encoding="utf-8")
        self.orch_conf().chmod(0o640)

    def holders(self, new=True):
        """The home of each account that holds a conf file of the project."""
        homes = {ORCH: self.home, "specwriter": self.account("specwriter"),
                 "ia": self.account("ia")}
        if new:
            homes["ib"] = self.account("ib")
        return homes

    def orch_conf(self):
        return self.home / ".config/jig" / f"{PROJECT}.conf"

    def conf_path(self, name):
        return self.holders()[name] / ".config/jig" / f"{PROJECT}.conf"

    def conf(self, name):
        text = self.conf_path(name).read_text(encoding="utf-8")
        return dict(line.split("=", 1) for line in text.splitlines()
                    if "=" in line and not line.startswith("#"))

    def add(self, *args):
        env = self.env(PATH=f"{self.bin_dir}:{os.environ['PATH']}", JIG_SSH=str(self.ssh),
                       FAKE=str(self.fake), JIG_SRV=str(self.srv), USER=ORCH, LOGNAME=ORCH)
        return run([TOOL, *args], env=env)

    def block(self):
        return self.srv / "blocks" / PROJECT / "add-ib.sh"

    def place_clones(self):
        """Give ib the two clones that the block makes, with their origins."""
        for repo in (f"{PROJECT}-dev", PROJECT):
            path = self.account("ib") / "ws/src" / repo
            for words in (["init", "-q", path],
                          ["-C", path, "remote", "add", "origin",
                           f"github-{repo}:{GITHUB}/{repo}"]):
                result = run(["git", *words], env=self.env())
                self.assertEqual(result.returncode, 0, result.stderr)

    def assert_refused(self, words, cause):
        """The run is refused with one line that holds cause, and no file changes."""
        before = self.snapshot()
        result = self.add(*words)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(cause, result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)
        self.assertEqual(self.snapshot(), before)


class JigAddAccountTest(JigAddAccountCase):

    def test_first_run_makes_the_account_part_and_the_block_and_waits_for_the_clones(self):
        # No clone of ib exists yet. The run makes the account part in ib, with a conf
        # file that holds the orchestrator's keys and no optional key, writes the block
        # with its seven steps, prints the line that runs it, and changes no conf file of
        # another account. Its last line says to run the block and then run again.
        result = self.add(PROJECT, "ib")
        self.assertEqual(result.returncode, 0, result.stderr)
        ib = self.account("ib")
        for path in ("ws/src", f"ws/prompts/{PROJECT}", f"ws/reviews/{PROJECT}",
                     f".ssh/{PROJECT}_dev_deploy", f".ssh/{PROJECT}_deploy"):
            self.assertTrue((ib / path).exists(), path)
        ssh_config = (ib / ".ssh/config").read_text(encoding="utf-8")
        for alias in (f"github-{PROJECT}-dev", f"github-{PROJECT}"):
            self.assertIn(f"Host {alias}\n", ssh_config)
        self.assertIn("hooks", (ib / ".claude/settings.json").read_text(encoding="utf-8"))
        conf = self.conf("ib")
        self.assertEqual(conf, {"REPO": f"~/ws/src/{PROJECT}-dev", "BRANCH": BRANCH,
                                "JIG_VERSION": VERSION, "ORCH_ACCOUNT": ORCH,
                                "SPEC_ACCOUNT": "specwriter", "IMPL_ACCOUNT": "ia",
                                "REV_ACCOUNT": "specwriter ia"})
        for name, text in self.before.items():
            self.assertEqual(self.conf_path(name).read_text(encoding="utf-8"), text, name)
        text = self.block().read_text(encoding="utf-8")
        for number in range(1, 8):
            self.assertIn(f'echo "step {number}:', text)
        digest = hashlib.sha256(self.block().read_bytes()).hexdigest()[:8]
        lines = result.stdout.splitlines()
        self.assertIn(f"# as {OWNER} on {HOST}", lines)
        self.assertIn(f"jig run {PROJECT} add-ib {digest}", lines)
        self.assertEqual(lines[-1], f"add-account: run the block add-ib, then run "
                                    f"jig add-account {PROJECT} ib again")

    def test_block_has_the_first_and_last_line_form_short_lines_and_no_placeholder(self):
        self.assertEqual(self.add(PROJECT, "ib").returncode, 0)
        text = self.block().read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual(lines[0], f"# add-ib  as {OWNER} on {HOST} — role: owner")
        self.assertEqual(lines[-1], "# end add-ib")
        self.assertEqual([line for line in lines if len(line) >= 75], [])
        self.assertIsNone(PLACEHOLDER.search(text), PLACEHOLDER.search(text))
        self.assertIn("# Readback. Expected:", text)
        self.assertIn(f"A_HOME={self.account('ib')}\n", text)
        self.assertEqual(run(["bash", "-n", self.block()]).returncode, 0)
        if shutil.which("shellcheck"):
            checked = run(["shellcheck", "-s", "bash", self.block()])
            self.assertEqual(checked.returncode, 0, checked.stdout)

    def run_block(self, place):
        """Run the whole block with stand-ins, place giving the word of each place."""
        (self.home / ".tmux.conf").write_text("set -g mouse on\n", encoding="utf-8")
        text = self.block().read_text(encoding="utf-8")
        header = text[text.index("set -eu"):text.index('echo "step 1:')]
        body = text[text.index('echo "step 1:'):]
        stubs = BLOCK_STUBS + f"place() {{ echo {place}; }}\n"
        return run(["bash", "-c", header + stubs + body], env=self.env(TMPDIR=str(self.tmp)))

    def test_block_does_each_step_in_the_account_and_keeps_what_exists_on_a_second_run(self):
        # With stand-ins for ssh and GitHub, the block makes both deploy keys of ib,
        # clones both repos on the project's branch, sets the hook path, the trust mark,
        # the policy rule, the status line and ~/.tmux.conf, and reads each back. A
        # second run, with both clones in place, keeps the clones and the rule.
        self.assertEqual(self.add(PROJECT, "ib").returncode, 0)
        first = self.run_block("absent")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        lines = first.stdout.splitlines()
        dev, product = f"ws/src/{PROJECT}-dev", f"ws/src/{PROJECT}"
        for line in ("on ib: true", f"key ib {PROJECT}-dev made", f"key ib {PROJECT} made",
                     f"on ib: git clone -q -b {BRANCH} github-{PROJECT}-dev:{GITHUB}/"
                     f"{PROJECT}-dev ~/{dev}",
                     f"on ib: git clone -q -b {BRANCH} github-{PROJECT}:{GITHUB}/{PROJECT} "
                     f"~/{product}",
                     f"on ib: [ ! -d ~/{product}/hooks ] || git -C ~/{product} config "
                     "core.hooksPath hooks",
                     "rule ib made", "tmux ib made", "rules=1", "kex ib@localhost: none",
                     f"kex github-{PROJECT}-dev as ib: none",
                     f"kex github-{PROJECT} as ib: none", "add-ib done"):
            self.assertIn(line, lines)
        self.assertTrue(any(line.startswith(f"clone {PROJECT}-dev cloned, head ")
                            for line in lines))
        self.assertTrue(any(line.startswith("ib statusLine ") for line in lines))
        self.assertIn(f"ib@localhost python3 -I - ib $HOME/{dev}", first.stdout)
        self.assertIn(f"ib@localhost python3 -I - {JIG_STATUS_LINE}", first.stdout)
        self.assertIn(f'user = "ib"\ncwd = "{self.account("ib")}/{dev}"\n'
                      'role = "implementer"\n', self.policy.read_text(encoding="utf-8"))
        second = self.run_block("kept")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertNotIn("git clone", second.stdout)
        for line in (f"clone {PROJECT}-dev kept", f"clone {PROJECT} kept", "rule ib kept",
                     "rules=1"):
            self.assertIn(line, second.stdout)

    def test_block_copies_the_token_of_the_first_account_and_sets_the_push_url(self):
        # With stand-ins, step 7 looks for the token file in ia, the first implementer
        # account of the project, sends it to ib, points the pushes of ib's product
        # clone at ib's copy, and reads back the token line of ib. The command that
        # writes the block reads no token itself.
        result = self.add(PROJECT, "ib")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("FIRST=ia\n", self.block().read_text(encoding="utf-8"))
        ran = self.run_block("absent")
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        lines = ran.stdout.splitlines()
        token = f"~/.config/jig/{PROJECT}-token"
        for line in ("step 7: token", f"on ia: [ -s {token} ]", "token ib copied from ia",
                     f"on ib: {INSTALLED_PUSH} ~/ws/src/{PROJECT} {token}",
                     f"on ib: [ -s {token} ]", "token ib: present"):
            self.assertIn(line, lines)
        self.assertIn(f"ib@localhost f={token}\numask 077\n", ran.stdout)
        self.assertLess(lines.index("tmux ib made"), lines.index("step 7: token"))
        self.assertLess(lines.index("--- readback add-ib"), lines.index("token ib: present"))

    def test_token_step_gives_the_account_the_text_and_mode_and_never_prints_it(self):
        # Step 7 runs over an ssh that works in the fixture homes. ia holds a token
        # file of mode 600 with a fixture text, and ib its product clone. After the
        # step, ib's file holds the same text with mode 600, the push URL of ib's
        # product clone is the https URL of the product, and the readback holds
        # "token ib: present". No output of the step holds any of the token's text.
        self.assertEqual(self.add(PROJECT, "ib").returncode, 0)
        self.place_clones()
        token_fixture(self, "ia", PROJECT)
        result = run_token_step(self, self.block().read_text(encoding="utf-8"), 7)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        copy = self.account("ib") / ".config/jig" / f"{PROJECT}-token"
        self.assertEqual(copy.read_text(encoding="utf-8"), FIXTURE_TOKEN)
        self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o600)
        assert_no_token_text(self, result)
        self.assertIn("token ib copied from ia", result.stdout.splitlines())
        self.assertIn("token ib: present", result.stdout.splitlines())
        pushurl = run(["git", "-C", self.account("ib") / "ws/src" / PROJECT, "config",
                       "--get", "remote.origin.pushurl"], env=self.env())
        self.assertEqual(pushurl.stdout.strip(), f"https://github.com/{GITHUB}/{PROJECT}.git")

    def test_token_step_with_no_token_in_the_first_account_copies_nothing(self):
        # ia has no token file yet. Step 7 gives ib no file, says that it copied
        # nothing, and the readback holds "token ib: missing".
        self.assertEqual(self.add(PROJECT, "ib").returncode, 0)
        self.place_clones()
        result = run_token_step(self, self.block().read_text(encoding="utf-8"), 7)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.account("ib") / ".config/jig" / f"{PROJECT}-token").exists())
        lines = result.stdout.splitlines()
        self.assertIn("token ib kept: no token file in ia", lines)
        self.assertIn("token ib: missing", lines)

    def test_token_step_that_gets_no_token_keeps_the_copy_that_exists(self):
        # The send from ia breaks off before any text: its file is gone between the
        # look and the send. The step stops with a line that names both accounts,
        # and ib keeps the copy that it had, with no new file left beside it.
        self.assertEqual(self.add(PROJECT, "ib").returncode, 0)
        self.place_clones()
        copy = self.account("ib") / ".config/jig" / f"{PROJECT}-token"
        copy.write_text("old-copy\n", encoding="utf-8")
        text = self.block().read_text(encoding="utf-8")
        # Only the look sees a file; the send finds none.
        text = text.replace('send="stat -c %a ~/$t && cat ~/$t"', 'send="false"')
        token_fixture(self, "ia", PROJECT)
        result = run_token_step(self, text, 7)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("add-ib: the token of ia was not copied to ib", result.stdout)
        self.assertEqual(copy.read_text(encoding="utf-8"), "old-copy\n")
        self.assertFalse(copy.with_name(f"{PROJECT}-token.new").exists())

    def test_block_stops_at_a_place_that_holds_something_else_before_any_clone(self):
        # A place that holds anything but a clone of its URL stops the clone step with
        # a line that names the place, and no clone is made in either place.
        self.assertEqual(self.add(PROJECT, "ib").returncode, 0)
        result = self.run_block("other")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"add-ib: ws/src/{PROJECT}-dev of ib is not a clone of "
                      f"github-{PROJECT}-dev:{GITHUB}/{PROJECT}-dev", result.stdout)
        self.assertNotIn("git clone", result.stdout)
        self.assertNotIn("step 4:", result.stdout)

    def test_second_run_with_the_clones_adds_the_account_to_every_conf_file_last_here(self):
        # Once both clones of ib are in place, a run adds ib to IMPL_ACCOUNT and
        # REV_ACCOUNT of every conf file of the project, each after a copy of the file
        # as it was, with the mode of the file kept. The orchestrator's line is last,
        # and the block keeps its hash.
        self.assertEqual(self.add(PROJECT, "ib").returncode, 0)
        digest = hashlib.sha256(self.block().read_bytes()).hexdigest()
        first_ib = self.conf_path("ib").read_text(encoding="utf-8")
        self.place_clones()
        result = self.add(PROJECT, "ib")
        self.assertEqual(result.returncode, 0, result.stderr)
        conf_lines_out = [line for line in result.stdout.splitlines()
                          if line.startswith("conf ")]
        self.assertEqual(conf_lines_out, ["conf ib: added", "conf specwriter: added",
                                          "conf ia: added", f"conf {ORCH}: added"])
        befores = {**self.before, "ib": first_ib}
        for name in self.holders():
            with self.subTest(name):
                conf = self.conf(name)
                self.assertEqual(conf["IMPL_ACCOUNT"], "ia ib")
                self.assertEqual(conf["REV_ACCOUNT"], "specwriter ia ib")
                copy = self.conf_path(name).with_name(f"{PROJECT}.conf.before-ib")
                self.assertEqual(copy.read_text(encoding="utf-8"), befores[name])
        self.assertEqual(self.orch_conf().stat().st_mode & 0o777, 0o640)
        self.assertEqual(hashlib.sha256(self.block().read_bytes()).hexdigest(), digest)
        self.assertEqual(result.stdout.splitlines()[-1],
                         f"add-account: ib is an implementer account of {PROJECT}")

    def test_run_after_a_complete_run_is_refused_and_changes_nothing(self):
        self.place_clones()
        self.assertEqual(self.add(PROJECT, "ib").returncode, 0)
        self.assertEqual(self.conf(ORCH)["IMPL_ACCOUNT"], "ia ib")
        self.assert_refused([PROJECT, "ib"], f"ib is an implementer account of {PROJECT} "
                                             "already")

    def test_account_that_ssh_cannot_reach_is_refused_with_nothing_written(self):
        (self.fake / "fails-ib").write_text("", encoding="utf-8")
        self.assert_refused([PROJECT, "ib"], "no ssh to ib@localhost")

    def test_project_that_is_not_on_this_host_is_refused(self):
        # No conf file of the project here, and then no block folder of it.
        self.assert_refused(["p2", "ib"], "project p2 is not on this host")
        (self.srv / "blocks" / PROJECT).rmdir()
        self.assert_refused([PROJECT, "ib"], f"project {PROJECT} is not on this host")

    def test_spec_writer_orchestrator_and_a_name_that_is_no_plain_word_are_refused(self):
        self.assert_refused([PROJECT, "specwriter"], "specwriter is SPEC_ACCOUNT")
        self.assert_refused([PROJECT, ORCH], f"{ORCH} is ORCH_ACCOUNT")
        self.assert_refused([PROJECT, "I/b"], "'I/b' is not an account name")

    def test_wrong_number_of_words_is_a_usage_error(self):
        for words in ([], [PROJECT], [PROJECT, "ib", "ic"]):
            result = self.add(*words)
            self.assertEqual(result.returncode, 2, words)
            self.assertIn("usage: jig add-account <project> <account>", result.stderr)

    def test_stop_at_the_conf_file_of_ia_leaves_the_orchestrator_out_and_a_rerun_ends_it(self):
        # ssh fails at the conf step in ia. The run stops with a line that names ia,
        # and the orchestrator's file does not name ib, so the next run is not refused:
        # it keeps the files that have ib, adds ib to the files of ia and of the
        # orchestrator, and keeps each copy that the first run made.
        self.place_clones()
        (self.fake / "fails-ia").write_text(CONF_STEP_WORDS, encoding="utf-8")
        stopped = self.add(PROJECT, "ib")
        self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
        self.assertIn("conf ia:", stopped.stderr)
        self.assertEqual(self.conf(ORCH)["IMPL_ACCOUNT"], "ia")
        self.assertEqual(self.conf("ia")["IMPL_ACCOUNT"], "ia")
        copies = {}
        for name in ("ib", "specwriter"):
            copy = self.conf_path(name).with_name(f"{PROJECT}.conf.before-ib")
            copies[copy] = (copy.read_bytes(), copy.stat().st_mtime_ns)
        kept_ib = self.conf_path("ib").read_bytes()
        (self.fake / "fails-ia").unlink()
        rerun = self.add(PROJECT, "ib")
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertEqual([line for line in rerun.stdout.splitlines() if line.startswith("conf ")],
                         ["conf ib: kept", "conf specwriter: kept", "conf ia: added",
                          f"conf {ORCH}: added"])
        self.assertEqual(self.conf_path("ib").read_bytes(), kept_ib)
        for copy, state in copies.items():
            self.assertEqual((copy.read_bytes(), copy.stat().st_mtime_ns), state, copy)
        for name in self.holders():
            self.assertEqual(self.conf(name)["IMPL_ACCOUNT"], "ia ib", name)


class ConfStepTest(JigAddAccountCase):
    """The conf step on a file that names the account in one of its two keys."""

    def test_a_file_that_names_the_account_in_rev_only_gets_no_second_copy_of_it(self):
        # A conf file set up by hand names ib in REV_ACCOUNT already, not in
        # IMPL_ACCOUNT: ib goes to IMPL_ACCOUNT, and REV_ACCOUNT keeps one ib.
        self.place_clones()
        self.orch_conf().write_text(conf_lines("ia", "specwriter ia ib"), encoding="utf-8")
        result = self.add(PROJECT, "ib")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.conf(ORCH)["IMPL_ACCOUNT"], "ia ib")
        self.assertEqual(self.conf(ORCH)["REV_ACCOUNT"], "specwriter ia ib")


if __name__ == "__main__":
    unittest.main()
