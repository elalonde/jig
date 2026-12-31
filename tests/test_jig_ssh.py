"""lib/jig_ssh.py: the key type and the key exchanges of host.conf, against doubles of ssh."""

import contextlib
import io
import os
import sys
import unittest
import unittest.mock

from tests import ssh_support
from tests.support import ROOT, TempTestCase, load_tool

sys.path.insert(0, str(ROOT / "lib"))

import jig_ssh  # noqa: E402
import jig_units  # noqa: E402

HYBRID = ssh_support.HYBRID
# The ssh command of every tool when the environment sets no JIG_SSH and host.conf no
# JIG_KEX, on a host whose ssh knows the three hybrid key exchanges.
DEFAULT = ["ssh", "-o", "BatchMode=yes", "-o", f"KexAlgorithms={HYBRID}"]


class JigSshCase(TempTestCase):
    """A fixture srv root with its host.conf, and the doubles first on PATH."""

    def setUp(self):
        super().setUp()
        self.srv = self.tmp / "srv"
        self.srv.mkdir()
        self.bin_dir = self.tmp / "bin"
        self.bin_dir.mkdir()
        self.fixture = self.tmp / "ssh-fixture"
        ssh_support.install(self.bin_dir, self.fixture)
        patched = {key: value for key, value in os.environ.items() if key != "JIG_SSH"}
        patched.update(PATH=f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}",
                       JIG_SRV=str(self.srv))
        environment = unittest.mock.patch.dict(os.environ, patched, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        # The list of host.conf is read once in a process; each test reads its own.
        jig_ssh.host_kex.cache_clear()
        self.addCleanup(jig_ssh.host_kex.cache_clear)

    def host_conf(self, text):
        (self.srv / "host.conf").write_text(text, encoding="utf-8")

    def kex_list(self, value):
        """Return the list for value and the lines that the check wrote to stderr."""
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            kex = jig_ssh.kex_list(value)
        return kex, stderr.getvalue().splitlines()

    def assert_kex_refused(self, value, line):
        with self.assertRaises(jig_ssh.SshError) as caught:
            self.kex_list(value)
        self.assertEqual(str(caught.exception), line)


class KeyTypeTest(JigSshCase):

    def test_no_key_type_is_ed25519(self):
        # With no KEY_TYPE the key is the type jig always made, with its own words.
        self.assertEqual(jig_ssh.check_key_type(None, deploy=True), "ed25519")
        self.assertEqual(jig_ssh.keygen_words("ed25519"), ["-t", "ed25519"])

    def test_each_value_maps_to_its_name_and_words(self):
        # The table of the spec: each value, the name that ssh -Q key must list, and
        # the words of ssh-keygen.
        expected = {
            "ed25519": ("ssh-ed25519", ["-t", "ed25519"]),
            "ecdsa-p256": ("ecdsa-sha2-nistp256", ["-t", "ecdsa", "-b", "256"]),
            "ecdsa-p384": ("ecdsa-sha2-nistp384", ["-t", "ecdsa", "-b", "384"]),
            "ecdsa-p521": ("ecdsa-sha2-nistp521", ["-t", "ecdsa", "-b", "521"]),
            "rsa-3072": ("ssh-rsa", ["-t", "rsa", "-b", "3072"]),
            "rsa-4096": ("ssh-rsa", ["-t", "rsa", "-b", "4096"]),
            "mldsa44-ed25519": ("ssh-mldsa44-ed25519", ["-t", "mldsa44-ed25519"]),
            "mldsa87-p384": ("ssh-mldsa87-p384", ["-t", "mldsa87-p384"]),
        }
        self.assertEqual({value: (name, list(words)) for value, (name, words, _)
                          in jig_ssh.KEY_TYPES.items()}, expected)
        ssh_support.set_lists(self.fixture, keys=[name for name, _ in expected.values()])
        for value, (_, words) in expected.items():
            with self.subTest(value):
                self.assertEqual(jig_ssh.check_key_type(value, deploy=False), value)
                self.assertEqual(jig_ssh.keygen_words(value), words)

    def test_github_documents_ed25519_ecdsa_and_rsa_and_no_hybrid_type(self):
        documented = {value for value, (_, _, yes) in jig_ssh.KEY_TYPES.items() if yes}
        self.assertEqual(documented, {"ed25519", "ecdsa-p256", "ecdsa-p384", "ecdsa-p521",
                                      "rsa-3072", "rsa-4096"})

    def test_a_value_outside_the_table_is_refused_with_its_name(self):
        # Neither dsa nor a security key nor a spelling of another case is a value.
        for value in ("dsa", "ed25519-sk", "ED25519", "rsa", "rsa-2048", ""):
            with self.subTest(value):
                with self.assertRaises(jig_ssh.SshError) as caught:
                    jig_ssh.check_key_type(value, deploy=False)
                self.assertEqual(str(caught.exception),
                                 f"KEY_TYPE={value}: not a key type of jig")

    def test_a_type_that_ssh_does_not_list_is_refused_with_the_missing_name(self):
        ssh_support.set_lists(self.fixture, keys=["ssh-ed25519", "ssh-rsa"])
        with self.assertRaises(jig_ssh.SshError) as caught:
            jig_ssh.check_key_type("ecdsa-p521", deploy=True)
        self.assertEqual(str(caught.exception), "KEY_TYPE=ecdsa-p521: ssh -Q key on this "
                                                "host does not list ecdsa-sha2-nistp521")

    def test_a_hybrid_type_is_refused_for_a_deploy_key_and_taken_otherwise(self):
        # With ssh able to make it, the hybrid type is refused for a deploy key on
        # GitHub, and taken for a key between accounts, with its words.
        ssh_support.set_lists(self.fixture,
                              keys=[*ssh_support.HOST_KEYS, "ssh-mldsa44-ed25519"])
        with self.assertRaises(jig_ssh.SshError) as caught:
            jig_ssh.check_key_type("mldsa44-ed25519", deploy=True)
        self.assertEqual(str(caught.exception),
                         "KEY_TYPE=mldsa44-ed25519: GitHub documents no deploy key of this type")
        self.assertEqual(jig_ssh.check_key_type("mldsa44-ed25519", deploy=False),
                         "mldsa44-ed25519")
        self.assertEqual(jig_ssh.keygen_words("mldsa44-ed25519"), ["-t", "mldsa44-ed25519"])

    def test_an_ssh_that_cannot_list_is_refused(self):
        # A failed ssh -Q gives no list to check against, so the check refuses.
        (self.fixture / "ssh-Q-key").unlink()
        with self.assertRaises(jig_ssh.SshError) as caught:
            jig_ssh.check_key_type("ed25519", deploy=True)
        self.assertEqual(str(caught.exception), "ssh -Q key exited 255")


class KexTest(JigSshCase):

    def test_no_key_gives_the_hybrid_ones_in_the_order_of_jig(self):
        # ssh -Q kex lists the hybrid names among classical ones and in another
        # order; the list holds only the hybrid ones, ML-KEM first, with no warning.
        self.assertEqual(self.kex_list(None), (HYBRID, []))

    def test_no_key_keeps_only_the_hybrid_ones_that_ssh_lists(self):
        ssh_support.set_lists(self.fixture, kex=[
            name for name in ssh_support.HOST_KEX if name != "mlkem768x25519-sha256"])
        self.assertEqual(self.kex_list(None),
                         ("sntrup761x25519-sha512,sntrup761x25519-sha512@openssh.com", []))

    def test_no_hybrid_one_on_the_host_or_an_empty_list_is_refused(self):
        # With no hybrid key exchange there is nothing to offer without a fall back.
        line = "JIG_KEX: no post-quantum hybrid key exchange on this host"
        for value in ("", " , ", ","):
            with self.subTest(value=value):
                self.assert_kex_refused(value, line)
        ssh_support.set_lists(self.fixture, kex=["curve25519-sha256", "ecdh-sha2-nistp256"])
        self.assert_kex_refused(None, line)

    def test_a_name_that_ssh_does_not_list_is_refused(self):
        # A mark that would make ssh add to its list, or take from it, is no name either.
        for value, name in (("nokex", "nokex"),
                            ("mlkem768x25519-sha256,nokex", "nokex"),
                            ("+curve25519-sha256", "+curve25519-sha256"),
                            ("^mlkem768x25519-sha256", "^mlkem768x25519-sha256")):
            with self.subTest(value=value):
                self.assert_kex_refused(
                    value, f"JIG_KEX: ssh -Q kex on this host does not list {name}")

    def test_a_classical_name_is_taken_with_one_warning_line(self):
        self.assertEqual(self.kex_list("curve25519-sha256"),
                         ("curve25519-sha256",
                          ["JIG_KEX: curve25519-sha256 is not a post-quantum hybrid key "
                           "exchange"]))

    def test_a_list_of_the_owner_keeps_its_order_and_warns_only_for_classical_names(self):
        kex, warnings = self.kex_list("sntrup761x25519-sha512, mlkem768x25519-sha256,"
                                      "curve25519-sha256")
        self.assertEqual(kex, "sntrup761x25519-sha512,mlkem768x25519-sha256,curve25519-sha256")
        self.assertEqual(warnings, ["JIG_KEX: curve25519-sha256 is not a post-quantum "
                                    "hybrid key exchange"])

    def test_host_kex_reads_jig_kex_of_host_conf(self):
        self.host_conf("JIG_KEX=sntrup761x25519-sha512\n")
        self.assertEqual(jig_ssh.host_kex(), "sntrup761x25519-sha512")


class SshCommandTest(JigSshCase):

    def test_without_jig_ssh_the_command_offers_only_the_list(self):
        self.assertEqual(jig_ssh.ssh_command(), DEFAULT)
        self.assertEqual(jig_ssh.ssh_command("curve25519-sha256"),
                         ["ssh", "-o", "BatchMode=yes", "-o", "KexAlgorithms=curve25519-sha256"])

    def test_a_jig_ssh_of_the_environment_is_kept_and_reads_no_list(self):
        # A JIG_SSH stays as it is, even with a JIG_KEX that would be refused, and no
        # ssh -Q runs for it.
        self.host_conf("JIG_KEX=nokex\n")
        os.environ["JIG_SSH"] = "stand-in -p 2222"
        self.assertEqual(jig_ssh.ssh_command(), ["stand-in", "-p", "2222"])
        self.assertEqual(ssh_support.calls(self.fixture, "ssh"), [])

    def test_a_bad_list_of_host_conf_is_refused(self):
        self.host_conf("JIG_KEX=nokex\n")
        with self.assertRaises(jig_ssh.SshError) as caught:
            jig_ssh.ssh_command()
        self.assertEqual(str(caught.exception),
                         "JIG_KEX: ssh -Q kex on this host does not list nokex")


class ToolCommandTest(JigSshCase):
    """The default of JIG_SSH in each tool that reaches another account by ssh."""

    def commands(self):
        """The ssh command of each tool for one account, by the name of the tool."""
        start = load_tool(ROOT / "libexec" / "jig-start")
        upgrade = load_tool(ROOT / "libexec" / "jig-upgrade")
        branch = load_tool(ROOT / "libexec" / "jig-branch")
        new = load_tool(ROOT / "libexec" / "jig-new")
        return {
            "jig start": lambda: start.remote_command("worker", ["true"]),
            "jig upgrade": lambda: upgrade.account_command("worker", "orch", ["check"]),
            "jig branch": lambda: branch.ssh_words(),
            "jig new": lambda: new.account_command("worker", {"ORCH_ACCOUNT": "orch"},
                                                   None, ["x"]),
            "jig status, wait and cat": lambda: jig_units.remote_command("worker", ["true"]),
        }, (start.worker.Refused, upgrade.Refusal, branch.Refusal, new.Refusal,
            jig_units.Refused)

    def test_each_tool_offers_only_the_list_without_jig_ssh(self):
        commands, _ = self.commands()
        for tool, command in commands.items():
            with self.subTest(tool):
                self.assertEqual(command()[:5], DEFAULT)

    def test_each_tool_keeps_a_jig_ssh_of_the_environment(self):
        commands, _ = self.commands()
        os.environ["JIG_SSH"] = "stand-in -p 2222"
        for tool, command in commands.items():
            with self.subTest(tool):
                self.assertEqual(command()[:3], ["stand-in", "-p", "2222"])
                self.assertNotIn("KexAlgorithms", " ".join(command()))

    def test_each_tool_refuses_a_list_that_ssh_cannot_use(self):
        # The refusal of each tool carries the line of the check, so the owner sees
        # which name of host.conf to change.
        # jig new checks the list before any change and hands it on, so its refusal
        # is in its own tests.
        commands, refusals = self.commands()
        del commands["jig new"]
        self.host_conf("JIG_KEX=nokex\n")
        for tool, command in commands.items():
            with self.subTest(tool):
                with self.assertRaises(refusals) as caught:
                    command()
                self.assertIn("JIG_KEX: ssh -Q kex on this host does not list nokex",
                              str(caught.exception))


class HostValueTest(JigSshCase):

    def test_the_last_line_of_a_key_counts_and_comments_do_not(self):
        self.host_conf("# KEY_TYPE=rsa-3072\nKEY_TYPE = ecdsa-p256\nOWNER=x\n"
                       "KEY_TYPE=ecdsa-p384\n")
        self.assertEqual(jig_ssh.host_value("KEY_TYPE"), "ecdsa-p384")

    def test_a_missing_file_or_key_is_none(self):
        self.assertIsNone(jig_ssh.host_value("KEY_TYPE"))
        self.host_conf("OWNER=x\n")
        self.assertIsNone(jig_ssh.host_value("KEY_TYPE"))

    def test_a_file_that_cannot_be_read_is_refused(self):
        (self.srv / "host.conf").mkdir()
        with self.assertRaises(jig_ssh.SshError) as caught:
            jig_ssh.host_value("KEY_TYPE")
        self.assertIn("cannot read", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
