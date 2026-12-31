"""Tests of the orchestrator's standing prompt that jig new writes, on accounts and ssh.

The standing prompt is impl/orch/ORCHESTRATOR.md of a new project's -dev clone. These
tests make a project with jig new in a fixture layout and read that file: how it spreads
implementer tasks over the implementer accounts, and what it asks of the ssh lines of a
block.
"""

import unittest

from tests.test_jig_new import PROJECT, JigNewCase


class StandingPromptAccountsTest(JigNewCase):
    def standing_prompt(self):
        """Make a project and return its standing prompt with every run of blanks as one space."""
        result = self.new(PROJECT)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.home / "ws/src" / f"{PROJECT}-dev" / "impl/orch/ORCHESTRATOR.md"
        return " ".join(path.read_text(encoding="utf-8").split())

    def part(self, text, start, end):
        """Return the part of the standing prompt from its heading start to the heading end."""
        self.assertIn(start, text)
        return text.split(start, 1)[1].split(end, 1)[0]

    def test_running_a_batch_spreads_implementer_tasks_over_every_implementer_account(self):
        # A project with more than one implementer account must run its independent
        # implementer tasks at the same time, one in each account, and must keep two
        # tasks that change one file apart. The part on batches gives the three rules.
        part = self.part(self.standing_prompt(), "## Running a batch", "## Session rules")
        for rule in ("A plan assumes every implementer account of `IMPL_ACCOUNT` in the "
                     "project's conf file, and no fixed number of them.",
                     "Give implementer tasks with no dependency between them to different "
                     "implementer accounts, on the first lines of their prompts, so that "
                     "they run at the same time, one in each account.",
                     "Two tasks that change one file depend on each other: name that "
                     "dependency, so that one runs after the other."):
            self.assertIn(rule, part)

    def test_unit_rules_run_implementer_units_at_once_only_in_two_accounts(self):
        # The old rule that two implementer units never run at once made an orchestrator
        # with two implementer accounts run its tasks one after the other. The unit rules
        # now limit that to one account, and the old sentence is nowhere in the file.
        text = self.standing_prompt()
        part = self.part(text, "## Unit rules", "## Waiting on a session")
        self.assertIn("One large session at a time per project and account. Two "
                      "implementer units never run at once in one implementer account, and "
                      "they run at once in two.", part)
        self.assertNotIn("Two implementer units never run at once.", text)

    def test_blocks_set_the_key_exchange_of_each_ssh_line_and_read_it_back(self):
        # A block whose ssh sets no key exchange can fall back to a classical one. The
        # part on blocks makes each ssh and scp line of a block of this host set the
        # list of the host key JIG_KEX from the host config of the fixture root, and
        # makes the readback name the key exchange of each destination.
        part = self.part(self.standing_prompt(), "## Blocks", "## Inbox")
        for rule in ("Each `ssh` and `scp` line of a block that runs on this host with "
                     "`jig run`, `GIT_SSH_COMMAND` included, sets `-o KexAlgorithms=` to "
                     f"the list of the host key `JIG_KEX` of `{self.srv}/host.conf`, with "
                     "no `+`, `-` or `^` before it,",
                     "With no key, the list is the post-quantum hybrid key exchanges of "
                     "OpenSSH that `ssh -Q kex` lists: `mlkem768x25519-sha256` first, then "
                     "`sntrup761x25519-sha512` and its older name.",
                     "The readback has the line `kex <destination>: <name>` for each "
                     "destination of the block,",
                     "`kex: algorithm: <name>` of one `ssh -v` connection with the same "
                     "options, or `kex <destination>: none` when that line is missing;",
                     "A block for another host keeps the ssh options that you checked for "
                     "that host."):
            self.assertIn(rule, part)


if __name__ == "__main__":
    unittest.main()
