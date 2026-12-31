"""lib/jig_ssh.py: the key type of host.conf, checked against doubles of ssh -Q."""

import os
import sys
import unittest
import unittest.mock

from tests import ssh_support
from tests.support import ROOT, TempTestCase

sys.path.insert(0, str(ROOT / "lib"))

import jig_ssh  # noqa: E402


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

    def host_conf(self, text):
        (self.srv / "host.conf").write_text(text, encoding="utf-8")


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
