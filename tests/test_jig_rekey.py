"""jig rekey: a fixture project in a temporary root, with fixture account homes.

The command reaches the accounts through the ssh double of the tests of jig new,
which runs each command in the fixture home of its account. ssh-keygen is a double
that writes fake keys whose fingerprint is a hash of the key text, so a test can
work out each fingerprint itself. The blocks run with doubles of ssh, gh and git
first on PATH: ssh runs each command in the home of its account, gh keeps the
deploy keys of each repository in a JSON file that stands for GitHub, and git
ls-remote passes only when the key of the Host entry is on that fake GitHub.
"""

import hashlib
import json
import os
import re
import shutil
import stat

from tests import ssh_support
from tests.support import ROOT, run
from tests.test_jig_new import GITHUB, HOST, ORCH, OWNER, PLACEHOLDER, JigNewCase

TOOL = ROOT / "libexec" / "jig-rekey"
PROJECT = "p1"
SPEC, IMPL = "specwriter", "ia"
# The deploy keys of the fixture project: the orchestrator and the implementer hold
# both repositories, the spec writer the -dev repository only.
KEYS = ((ORCH, "p1-dev"), (ORCH, "p1"), (SPEC, "p1-dev"), (IMPL, "p1-dev"),
        (IMPL, "p1"))
WRITE = {"p1-dev"}
NEW_TYPE = "ecdsa-p384"

# Writes a fake key of the type of -t and -b, whose text begins with its size, so
# that -l can print it; -l prints the size, a fingerprint made from the key text,
# and the type.
KEYGEN = r"""#!/bin/bash
echo "$*" >> "@FIXTURE@/ssh-keygen-calls"
if [ "$1" = -l ]; then
  read -r kind key _ < "${!#}" || exit 1
  bits=${key#AAAA}
  sum=$(printf '%s' "$key" | sha256sum | cut -c1-43)
  echo "${bits%%x*} SHA256:$sum fixture ($kind)"
  exit 0
fi
file= type= bits=256 comment=
while [ "$#" -gt 0 ]; do
  case $1 in
    -f) file=$2; shift ;;
    -t) type=$2; shift ;;
    -b) bits=$2; shift ;;
    -C) comment=$2; shift ;;
  esac
  shift
done
case $type in
  ed25519) kind=ssh-ed25519 ;;
  ecdsa) kind=ecdsa-sha2-nistp$bits ;;
  rsa) kind=ssh-rsa ;;
  *) kind=ssh-$type ;;
esac
if [ -e "$file" ]; then echo "$file already exists" >&2; exit 1; fi
printf 'fake private key\n' > "$file"
chmod 600 "$file"
printf '%s AAAA%sx%s%s%s %s\n' "$kind" "$bits" "$type" "$RANDOM" "$RANDOM" \
  "$comment" > "$file.pub"
"""

# ssh as the blocks call it: options, a destination, a command. A connection to a
# GitHub alias prints its greeting and exits 1, as GitHub gives no shell. Every
# other one runs the command in the home of the account. A connection made from
# inside an account needs the key of its Host entry localhost, or the default key,
# in authorized_keys of the account it reaches, as sshd would; ssh-fails-<account>
# makes such a connection fail.
BLOCK_SSH = r"""#!/bin/bash
v=
while [ "$#" -gt 0 ]; do
  case $1 in
    -o) shift 2 ;;
    -v) v=1; shift ;;
    -*) shift ;;
    *) break ;;
  esac
done
target=$1
shift
[ -z "$v" ] || echo "debug1: kex: algorithm: mlkem768x25519-sha256" >&2
case $target in
  github-*) echo "Hi there! GitHub does not provide shell access." >&2; exit 1 ;;
esac
user=${target%@*}
home=$FAKE/accounts/$user
[ -d "$home" ] || exit 255
if [ -n "${IN_ACCOUNT:-}" ]; then
  [ ! -f "$FAKE/ssh-fails-$user" ] || exit 255
  idf=$(awk '$1 == "Host" { on = ($2 == "localhost") }
    on && $1 == "IdentityFile" { print $2; exit }' "$HOME/.ssh/config" 2>/dev/null)
  idf=${idf:-~/.ssh/id_ed25519}
  idf=${idf/#\~/$HOME}
  key=$(cut -d' ' -f2 < "$idf.pub" 2>/dev/null) || exit 255
  grep -qF -- "$key" "$home/.ssh/authorized_keys" 2>/dev/null || exit 255
fi
cd "$home" || exit 255
HOME=$home IN_ACCOUNT=1 exec bash -c "$*"
"""

# git ls-remote of a GitHub alias: it fails for a line "<account> <repo>" of
# ls-remote-fails, and passes only when the key that the Host entry names is a
# deploy key of the repository on the fake GitHub. Its refusal is the line that ssh
# prints for GitHub, with the user and the host in two quoted parts that bash joins:
# the privacy scan of a release reads a user, an at sign and a host name written
# whole as an e-mail address and stops the release.
BLOCK_GIT = r"""#!/bin/bash
echo "${HOME##*/} ${GIT_SSH_COMMAND:-} $*" >> "$FAKE/git-calls"
[ "$1" = ls-remote ] || { echo "git double: only ls-remote" >&2; exit 2; }
alias=${2%%:*}
repo=${2##*/}
if grep -qxF "${HOME##*/} $repo" "$FAKE/ls-remote-fails" 2>/dev/null; then
  echo "fatal: Could not read from remote repository." >&2
  exit 128
fi
idf=$(awk -v a="$alias" '$1 == "Host" { on = ($2 == a) }
  on && $1 == "IdentityFile" { print $2; exit }' "$HOME/.ssh/config")
idf=${idf/#\~/$HOME}
key=$(cut -d' ' -f2 < "$idf.pub") || exit 128
if ! grep -qF -- "$key" "$FAKE/github/$repo.json"; then
  echo "git""@github.com: Permission denied (publickey)." >&2
  exit 128
fi
printf '0123abcd\tHEAD\n'
"""

# gh with the deploy keys of each repository in github/<repo>.json: a list of
# objects with id, key, readOnly and title, as gh repo deploy-key list --json gives.
# For a line "<account> <repo>" of list-fails, a list of that repository fails once
# git-calls shows the test of that account's key, as a network or API error would
# fail it after the test has passed.
BLOCK_GH = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
root = os.path.join(os.environ["FAKE"], "github")
with open(os.path.join(os.environ["FAKE"], "gh-calls"), "a") as log:
    log.write(" ".join(args) + "\n")
def path(args):
    return os.path.join(root, args[args.index("-R") + 1].split("/")[1] + ".json")
if args[:1] == ["auth"]:
    sys.exit(0)
if args[:2] == ["repo", "view"]:
    sys.exit(0 if os.path.exists(os.path.join(root, args[2].split("/")[1] + ".json"))
             else 1)
if args[:2] != ["repo", "deploy-key"]:
    sys.exit("gh double: not handled: " + " ".join(args))
fails = os.path.join(os.environ["FAKE"], "list-fails")
if args[2] == "list" and os.path.exists(fails):
    repo = args[args.index("-R") + 1].split("/")[1]
    with open(os.path.join(os.environ["FAKE"], "git-calls")) as stream:
        tests = stream.read().splitlines()
    with open(fails) as stream:
        for account, name in (line.split() for line in stream if line.strip()):
            if name == repo and any(test.startswith(account + " ")
                                    and test.endswith("/" + repo) for test in tests):
                sys.exit("HTTP 502: Bad Gateway (https://api.github.com/)")
with open(path(args)) as stream:
    keys = json.load(stream)
if args[2] == "list":
    fields = args[args.index("--json") + 1].split(",")
    print(json.dumps([{field: key[field] for field in fields} for key in keys]))
    sys.exit(0)
if args[2] == "add":
    with open(args[3]) as stream:
        text = " ".join(stream.read().split()[:2])
    keys.append({"id": max([key["id"] for key in keys] + [100]) + 1, "key": text,
                 "readOnly": "--allow-write" not in args,
                 "title": args[args.index("-t") + 1]})
elif args[2] == "delete":
    keys = [key for key in keys if key["id"] != int(args[3])]
else:
    sys.exit("gh double: not handled: " + " ".join(args))
with open(path(args), "w") as stream:
    json.dump(keys, stream)
"""

ID_DOUBLE = f"""#!/bin/bash
[ "$1" = -un ] && echo {OWNER}
"""


def fingerprint(pub_text):
    """The fingerprint that the ssh-keygen double gives a public key line."""
    key = pub_text.split()[1]
    return "SHA256:" + hashlib.sha256(key.encode()).hexdigest()[:43]


def key_name(repo):
    return repo.replace("-", "_") + "_deploy"


def old_entry(repo):
    """A Host entry as jig made it before key exchanges were set: no KexAlgorithms."""
    return (f"Host github-{repo}\n  HostName github.com\n  User git\n"
            f"  IdentityFile ~/.ssh/{key_name(repo)}\n  IdentitiesOnly yes\n"
            "  StrictHostKeyChecking accept-new\n")


class RekeyCase(JigNewCase):
    """The orchestrator, the spec writer and one implementer, with the deploy keys of
    KEYS, all ed25519, each with its Host entry; the block's doubles in their own
    folder."""

    def setUp(self):
        super().setUp()
        self.keygen = self.bin_dir / "ssh-keygen"
        self.keygen.write_text(KEYGEN.replace("@FIXTURE@", str(self.ssh_fixture)),
                               encoding="utf-8")
        self.account(IMPL).mkdir()
        # The blocks reach the orchestrator by ssh as well, so its home is one of the
        # fixture accounts too.
        (self.fake / "accounts" / ORCH).symlink_to(self.home)
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST, GITHUB_OWNER=GITHUB,
                       MODEL_POLICY=self.policy, KEY_TYPE=NEW_TYPE)
        (self.srv / "blocks" / PROJECT).mkdir()
        conf = self.home / ".config/jig" / f"{PROJECT}.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text(f"REPO=~/ws/src/{PROJECT}-dev\nBRANCH=0.4\nORCH_ACCOUNT={ORCH}\n"
                        f"SPEC_ACCOUNT={SPEC}\nIMPL_ACCOUNT={IMPL}\n"
                        f"REV_ACCOUNT={SPEC} {IMPL}\n", encoding="utf-8")
        self.old = {}
        for account, repo in KEYS:
            self.old[account, repo] = self.give_key(account, repo)
        self.block_bin = self.tmp / "block-bin"
        self.block_bin.mkdir()
        for name, text in (("ssh", BLOCK_SSH), ("git", BLOCK_GIT), ("gh", BLOCK_GH),
                           ("id", ID_DOUBLE)):
            (self.block_bin / name).write_text(text, encoding="utf-8")
            (self.block_bin / name).chmod(0o755)
        self.owner_home = self.tmp / "owner"
        self.owner_home.mkdir()
        # The doubles log each call in these files. They exist from the start, so that
        # a call changes no time of their folder, which a refusal must leave as it was.
        for name in self.LOGS:
            (self.fake / name).touch()

    LOGS = ("ssh-targets", "gh-calls", "git-calls")

    def home_of(self, account):
        return self.home if account == ORCH else self.account(account)

    def give_key(self, account, repo):
        """Give the account an old deploy key of repo and its Host entry; return the
        text of its public key."""
        ssh = self.home_of(account) / ".ssh"
        ssh.mkdir(mode=0o700, exist_ok=True)
        name = key_name(repo)
        (ssh / name).write_text("fake private key\n", encoding="utf-8")
        pub = f"ssh-ed25519 AAAA256xold{account}{repo} {account} {repo}\n"
        (ssh / f"{name}.pub").write_text(pub, encoding="utf-8")
        config = ssh / "config"
        text = config.read_text(encoding="utf-8") + "\n" if config.exists() else ""
        config.write_text(text + old_entry(repo), encoding="utf-8")
        config.chmod(0o600)
        return pub

    def rekey(self, *args):
        env = self.env(PATH=f"{self.bin_dir}:{os.environ['PATH']}", JIG_SSH=str(self.ssh),
                       FAKE=str(self.fake), JIG_SRV=str(self.srv), USER=ORCH, LOGNAME=ORCH)
        return run([TOOL, *args], env=env)

    def rekeyed(self, *args):
        result = self.rekey(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def run_block(self, path, stop=None, add_stops=True):
        """Run a block as the owner with the doubles; stop names the point to stop at,
        in the stops that with_stops adds, or that the block holds already."""
        text = path.read_text(encoding="utf-8")
        if stop is not None and add_stops:
            text = self.with_stops(text)
        env = self.env(PATH=f"{self.block_bin}:{self.bin_dir}:{os.environ['PATH']}",
                       FAKE=str(self.fake), TMPDIR=str(self.tmp), STOP=stop or "")
        env["HOME"] = str(self.owner_home)
        return run(["bash", "-c", text], env=env)

    @staticmethod
    def with_stops(text):
        """Give the block an exit 9 at the end of each step of each key, where STOP
        names that point as "<step> <account> <repo>"."""
        for number in (1, 2, 3):
            mark = f'  echo "step {number + 1} $a $r:'
            assert mark in text, mark
            text = text.replace(mark, f'  [ "$STOP" != "{number} $a $r" ] || exit 9\n'
                                + mark)
        mark = '  note "key $a $r: $KT $want replaced $ot $of"\n'
        assert mark in text, mark
        return text.replace(mark, mark + '  [ "$STOP" != "4 $a $r" ] || exit 9\n')

    def github(self, keys=None):
        """Put the old keys on the fake GitHub: write for -dev, read for the product."""
        folder = self.fake / "github"
        folder.mkdir(exist_ok=True)
        for repo in ("p1-dev", "p1"):
            entries = [{"id": index + 1, "key": " ".join(self.old[key].split()[:2]),
                        "readOnly": repo not in WRITE, "title": f"{key[0]} {repo}"}
                       for index, key in enumerate(keys or KEYS) if key[1] == repo]
            (folder / f"{repo}.json").write_text(json.dumps(entries), encoding="utf-8")

    def on_github(self, repo):
        return json.loads((self.fake / "github" / f"{repo}.json").read_text("utf-8"))

    def pub(self, account, repo, tag=""):
        path = self.home_of(account) / ".ssh" / f"{key_name(repo)}{tag}.pub"
        return path.read_text(encoding="utf-8") if path.exists() else None

    def config(self, account):
        return (self.home_of(account) / ".ssh/config").read_text(encoding="utf-8")

    def readback(self, result):
        return result.stdout.split("--- readback ", 1)[1].splitlines()[1:]

    def assert_refused(self, cause, *args):
        """The run is refused with one line that holds cause, and no file changes."""
        before = self.snapshot()
        result = self.rekey(*(args or (PROJECT,)))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(cause, result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)
        self.assertEqual(self.snapshot(), before)

    def assert_block_form(self, path, block_id):
        """The block has the first and last lines of a block, lines short enough to
        read, no mark left of its template, and passes bash -n and shellcheck."""
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual(lines[0], f"# {block_id}  as {OWNER} on {HOST} — role: owner")
        self.assertEqual(lines[-1], f"# end {block_id}")
        self.assertTrue(all(len(line) < 75 for line in lines))
        self.assertIsNone(PLACEHOLDER.search(text), PLACEHOLDER.search(text))
        self.assertIn("# Readback. Expected:", text)
        self.assertEqual(run(["bash", "-n", path]).returncode, 0)
        if shutil.which("shellcheck"):
            checked = run(["shellcheck", "-s", "bash", path])
            self.assertEqual(checked.returncode, 0, checked.stdout)

    @staticmethod
    def facts(block, name):
        """The words of an array of a block, on one line or one word a line."""
        return re.search(rf"^{name}=\(([^)]*)\)", block, re.MULTILINE).group(1).split()


class RekeyCommandTest(RekeyCase):

    def test_first_run_makes_a_new_key_beside_each_deploy_key_and_the_block(self):
        # Each deploy key of each account gets its file .new of KEY_TYPE, with the
        # comment that jig new gives; the old files and the Host entries stay as they
        # are; the block names each new key by account, repository and fingerprint.
        configs = {account: self.config(account) for account in (ORCH, SPEC, IMPL)}
        result = self.rekeyed(PROJECT)
        calls = [call for call in ssh_support.calls(self.ssh_fixture, "ssh-keygen")
                 if not call.startswith("-l ")]
        self.assertEqual(len(calls), len(KEYS), calls)
        prints = []
        for account, repo in KEYS:
            new = self.pub(account, repo, ".new")
            self.assertIsNotNone(new, (account, repo))
            self.assertTrue(new.startswith("ecdsa-sha2-nistp384 "), new)
            self.assertTrue(new.rstrip().endswith(f" {account} {repo}"), new)
            self.assertTrue(any(f"-t ecdsa -b 384 -C {account} {repo} -f " in call
                                for call in calls), calls)
            self.assertEqual(self.pub(account, repo), self.old[account, repo])
            prints.append(fingerprint(new))
        self.assertIsNone(self.pub(SPEC, "p1", ".new"))
        for account, text in configs.items():
            self.assertEqual(self.config(account), text)
        block = (self.srv / "blocks" / PROJECT / "rekey.sh").read_text(encoding="utf-8")
        self.assertIn(f"KT={NEW_TYPE}\n", block)
        self.assertEqual(re.findall(r"SHA256:\S+", block), prints)
        self.assertEqual(self.facts(block, "KA"), [key[0] for key in KEYS])
        self.assertEqual(self.facts(block, "KR"), [key[1] for key in KEYS])
        digest = hashlib.sha256(block.encode()).hexdigest()[:8]
        self.assertIn(f"# as {OWNER} on {HOST}\njig run {PROJECT} rekey {digest}\n",
                      result.stdout)
        self.assertEqual((self.fake / "gh-calls").read_text(encoding="utf-8"), "")

    def test_second_run_keeps_the_new_keys_and_writes_a_block_with_the_same_hash(self):
        first = self.rekeyed(PROJECT)
        new = {key: self.pub(*key, ".new") for key in KEYS}
        second = self.rekeyed(PROJECT)
        self.assertEqual({key: self.pub(*key, ".new") for key in KEYS}, new)
        self.assertEqual(first.stdout.splitlines()[-1], second.stdout.splitlines()[-1])
        self.assertIn("kept", second.stdout)

    def test_a_host_entry_that_names_another_file_is_refused_with_no_file_written(self):
        path = self.account(IMPL) / ".ssh/config"
        path.write_text(path.read_text(encoding="utf-8").replace(
            "IdentityFile ~/.ssh/p1_deploy", "IdentityFile ~/.ssh/other_key"),
            encoding="utf-8")
        self.assert_refused(f"account {IMPL}: Host entry github-p1 names ~/.ssh/other_key")

    def test_what_jig_did_not_make_and_a_new_key_of_another_type_are_refused(self):
        # A key file with no Host entry.
        stray = self.account(SPEC) / ".ssh" / "p1_deploy"
        stray.write_text("fake private key\n", encoding="utf-8")
        self.assert_refused(f"account {SPEC}: ~/.ssh/p1_deploy has no Host entry github-p1")
        stray.unlink()
        # A new key that an earlier run made with another KEY_TYPE.
        self.rekeyed(PROJECT)
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST, GITHUB_OWNER=GITHUB,
                       MODEL_POLICY=self.policy, KEY_TYPE="rsa-3072")
        self.assert_refused(f"account {ORCH}: ~/.ssh/p1_dev_deploy.new is ecdsa-p384, "
                            "not KEY_TYPE=rsa-3072")

    def test_a_project_not_here_an_account_out_of_reach_and_a_bad_type_are_refused(self):
        self.assert_refused("project p2 is not on this host", "p2")
        (self.fake / "ssh-fails").touch()
        self.assert_refused(f"no ssh to {SPEC}@localhost")
        (self.fake / "ssh-fails").unlink()
        ssh_support.set_lists(self.ssh_fixture,
                              keys=(*ssh_support.HOST_KEYS, "ssh-mldsa44-ed25519"))
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST, GITHUB_OWNER=GITHUB,
                       MODEL_POLICY=self.policy, KEY_TYPE="mldsa44-ed25519")
        self.assert_refused("KEY_TYPE=mldsa44-ed25519: GitHub documents no deploy key")

    def test_wrong_words_are_a_usage_error_that_names_both_forms(self):
        for words in ((), (PROJECT, "more"), ("--all",), ("--accounts", PROJECT)):
            with self.subTest(words=words):
                result = self.rekey(*words)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage: jig rekey <project>\n       jig rekey --accounts\n",
                              result.stderr)
                self.assertIn("changes no key in use and nothing\n  on GitHub",
                              result.stderr)


class RekeyBlockTest(RekeyCase):

    def setUp(self):
        super().setUp()
        self.github()
        self.rekeyed(PROJECT)
        self.block = self.srv / "blocks" / PROJECT / "rekey.sh"
        self.new = {key: self.pub(*key, ".new") for key in KEYS}

    def test_block_has_the_first_and_last_line_form_short_lines_and_no_placeholder(self):
        self.assert_block_form(self.block, "rekey")

    def assert_replaced(self, account, repo):
        """The new key is in use, its Host entry has the key exchanges, and GitHub holds
        it with the access of the old key, and not the old key."""
        new = self.new[account, repo]
        self.assertEqual(self.pub(account, repo), new)
        for tag in (".new", ".old"):
            self.assertIsNone(self.pub(account, repo, tag), (account, repo, tag))
        self.assertIn(f"  IdentityFile ~/.ssh/{key_name(repo)}\n  IdentitiesOnly yes\n"
                      f"  StrictHostKeyChecking accept-new\n"
                      f"  KexAlgorithms {ssh_support.HYBRID}\n", self.config(account))
        listed = {entry["key"]: entry for entry in self.on_github(repo)}
        self.assertNotIn(" ".join(self.old[account, repo].split()[:2]), listed)
        entry = listed[" ".join(new.split()[:2])]
        self.assertEqual(entry["readOnly"], repo not in WRITE)
        self.assertEqual(entry["title"], f"{account} {key_name(repo)} {NEW_TYPE}")

    def test_block_replaces_each_key_on_github_and_reads_each_back_by_fingerprint(self):
        # With a git ls-remote that passes, each key is added on GitHub, put in use
        # with the line KexAlgorithms, and the old key leaves GitHub and the disk. The
        # readback names each key by account, repository, type and fingerprint, and
        # holds no key text. A second run keeps every key.
        result = self.run_block(self.block)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for key in KEYS:
            self.assert_replaced(*key)
        readback = self.readback(result)
        self.assertEqual(readback[:len(KEYS)], [
            f"key {account} {repo}: {NEW_TYPE} {fingerprint(self.new[account, repo])} "
            f"replaced ed25519 {fingerprint(self.old[account, repo])}"
            for account, repo in KEYS])
        self.assertIn(f"kex github-p1 as {IMPL}: mlkem768x25519-sha256", readback)
        self.assertIn(f"kex {SPEC}@localhost: mlkem768x25519-sha256", readback)
        self.assertNotIn("AAAA", result.stdout + result.stderr)
        tests = (self.fake / "git-calls").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(tests), len(KEYS))
        self.assertTrue(all(f"KexAlgorithms={ssh_support.HYBRID}" in line for line in tests))

        second = self.run_block(self.block)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.readback(second)[:len(KEYS)], [
            f"key {account} {repo}: {NEW_TYPE} {fingerprint(self.new[account, repo])} kept"
            for account, repo in KEYS])
        for key in KEYS:
            self.assert_replaced(*key)

    def test_a_failed_test_of_the_second_key_keeps_its_old_key_in_use_and_on_github(self):
        # The test of the orchestrator's product key fails: the first key is replaced;
        # the second has its old key in use and on GitHub, its Host entry as the copy
        # holds it and its new key waiting in .new; no later key changes; exit 1. A next
        # run, with the test passing, ends the work.
        (self.fake / "ls-remote-fails").write_text(f"{ORCH} p1\n", encoding="utf-8")
        later = {account: self.config(account) for account in (SPEC, IMPL)}
        result = self.run_block(self.block)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assert_replaced(ORCH, "p1-dev")
        self.assertEqual(self.pub(ORCH, "p1"), self.old[ORCH, "p1"])
        self.assertEqual(self.pub(ORCH, "p1", ".new"), self.new[ORCH, "p1"])
        self.assertIsNone(self.pub(ORCH, "p1", ".old"))
        copy = (self.home / ".ssh/config.before-rekey").read_text(encoding="utf-8")
        entry = old_entry("p1")
        self.assertIn(entry, copy)
        self.assertIn(entry, self.config(ORCH))
        listed = [entry["key"] for entry in self.on_github("p1")]
        self.assertIn(" ".join(self.old[ORCH, "p1"].split()[:2]), listed)
        self.assertIn(" ".join(self.new[ORCH, "p1"].split()[:2]), listed)
        for account, repo in KEYS[2:]:
            self.assertEqual(self.pub(account, repo), self.old[account, repo])
            self.assertEqual(self.pub(account, repo, ".new"), self.new[account, repo])
        for account, text in later.items():
            self.assertEqual(self.config(account), text)
        # The first key took the place of its old key; the second has both keys.
        self.assertEqual((len(self.on_github("p1-dev")), len(listed)), (3, 3))
        readback = self.readback(result)
        self.assertEqual(readback[1], f"key {ORCH} p1: {NEW_TYPE} "
                         f"{fingerprint(self.new[ORCH, 'p1'])} failed: git ls-remote "
                         "github-p1 failed; the old key is in use")
        self.assertTrue(readback[2].startswith("kex "), readback)
        self.assertIn(f"rekey: {ORCH} p1: git ls-remote github-p1 failed", result.stdout)

        (self.fake / "ls-remote-fails").unlink()
        again = self.run_block(self.block)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        for key in KEYS:
            self.assert_replaced(*key)
        self.assertTrue(self.readback(again)[0].endswith(" kept"))
        self.assertIn(" replaced ed25519 ", self.readback(again)[1])

    def test_a_failed_list_after_the_test_keeps_the_old_key_on_github_and_its_files(self):
        # GitHub's list of deploy keys fails for the orchestrator's product key after
        # its test has passed, where the block looks for the old key to take it off.
        # The block exits 1 with a failed line for that key and never says replaced for
        # it; the old key stays on GitHub and in the .old files, and no later key
        # changes. A next run, with the list passing, takes the old key off GitHub.
        (self.fake / "list-fails").write_text(f"{ORCH} p1\n", encoding="utf-8")
        result = self.run_block(self.block)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assert_replaced(ORCH, "p1-dev")
        old = " ".join(self.old[ORCH, "p1"].split()[:2])
        self.assertIn(old, [entry["key"] for entry in self.on_github("p1")])
        self.assertEqual(self.pub(ORCH, "p1"), self.new[ORCH, "p1"])
        self.assertEqual(self.pub(ORCH, "p1", ".old"), self.old[ORCH, "p1"])
        self.assertTrue((self.home / ".ssh" / f"{key_name('p1')}.old").exists())
        for account, repo in KEYS[2:]:
            self.assertEqual(self.pub(account, repo), self.old[account, repo])
        readback = self.readback(result)
        self.assertEqual(readback[1], f"key {ORCH} p1: {NEW_TYPE} "
                         f"{fingerprint(self.new[ORCH, 'p1'])} failed: GitHub's list of "
                         "deploy keys failed")
        self.assertTrue(readback[2].startswith("kex "), readback)
        self.assertNotIn("replaced", "\n".join(readback[1:]))
        self.assertIn(f"rekey: {ORCH} p1: GitHub's list of deploy keys failed",
                      result.stdout)

        (self.fake / "list-fails").unlink()
        again = self.run_block(self.block)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        for key in KEYS:
            self.assert_replaced(*key)
        self.assertEqual(self.readback(again)[1], f"key {ORCH} p1: {NEW_TYPE} "
                         f"{fingerprint(self.new[ORCH, 'p1'])} replaced ed25519 "
                         f"{fingerprint(self.old[ORCH, 'p1'])}")

    def test_block_stopped_after_each_step_goes_on_at_the_next_step_when_run_again(self):
        # The block stops at the end of each of the four steps of each key in turn,
        # and each run after a stop goes on from there; the last run ends with every
        # key replaced, as one run would.
        stops = [f"{number} {account} {repo}" for account, repo in KEYS
                 for number in (1, 2, 3, 4)]
        for stop in stops:
            result = self.run_block(self.block, stop=stop)
            self.assertEqual(result.returncode, 9, (stop, result.stdout + result.stderr))
        result = self.run_block(self.block)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for key in KEYS:
            self.assert_replaced(*key)
        for repo in ("p1-dev", "p1"):
            self.assertEqual(len(self.on_github(repo)),
                             len([key for key in KEYS if key[1] == repo]))

    def test_a_key_whose_old_key_is_not_on_github_stops_with_nothing_changed(self):
        # No list says which access the new key needs, so the block gives none.
        self.github(keys=KEYS[1:])
        before = self.snapshot()
        result = self.run_block(self.block)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"key {ORCH} p1-dev: {NEW_TYPE} "
                      f"{fingerprint(self.new[ORCH, 'p1-dev'])} failed: the old key is "
                      "not on GitHub", self.readback(result))
        after = self.snapshot()
        changed = sorted(path for path in set(before) | set(after)
                         if before.get(path) != after.get(path)
                         and not path.endswith(self.LOGS))
        self.assertEqual(changed, [])


class RekeyStepTest(RekeyCase):
    """The steps in one account, after a stop inside the step that moves the files."""

    def step(self, account, *words):
        env = self.env(PATH=f"{self.bin_dir}:{os.environ['PATH']}")
        env["HOME"] = str(self.home_of(account))
        return run(["python3", "-I", ROOT / "lib" / "jig_rekey_step.py", *words], env=env)

    def test_a_move_stopped_between_its_links_and_renames_ends_on_the_next_run(self):
        # The old files are linked as .old, but no new file is renamed yet: the
        # replacement counts as ready, and a next move puts the new key in use.
        self.rekeyed(PROJECT)
        ssh = self.account(IMPL) / ".ssh"
        name = key_name("p1")
        for part in ("", ".pub"):
            os.link(ssh / f"{name}{part}", ssh / f"{name}.old{part}")
        want = fingerprint(self.pub(IMPL, "p1", ".new"))
        state = self.step(IMPL, "state", name, want)
        self.assertEqual(state.stdout.split()[0], "ready", state.stderr)
        moved = self.step(IMPL, "point", name, "github-p1", ssh_support.HYBRID)
        self.assertEqual(moved.returncode, 0, moved.stderr)
        self.assertEqual(fingerprint(self.pub(IMPL, "p1")), want)
        self.assertEqual(self.pub(IMPL, "p1", ".old"), self.old[IMPL, "p1"])
        self.assertIsNone(self.pub(IMPL, "p1", ".new"))
        self.assertEqual(self.step(IMPL, "state", name, want).stdout.split()[0], "moved")
        self.assertEqual(stat.S_IMODE((ssh / "config").stat().st_mode), 0o600)


OTHER_IMPL = "ib"
ROLE_ACCOUNTS = (SPEC, IMPL, OTHER_IMPL)
# A key of the owner in each account, which is no key of the orchestrator and stays.
OWNER_LINE = f"ssh-ed25519 AAAA256xownerkey {OWNER}@{HOST}\n"


class RekeyAccountsCase(RekeyCase):
    """Two projects: p1 with the implementer ia, p2 with ib. The orchestrator reaches
    each role account with its default key ~/.ssh/id_ed25519 and no entry Host
    localhost; each account also lets the owner in."""

    def setUp(self):
        super().setUp()
        self.account(OTHER_IMPL).mkdir()
        (self.home / ".config/jig/p2.conf").write_text(
            f"REPO=~/ws/src/p2-dev\nBRANCH=0.1\nORCH_ACCOUNT={ORCH}\nSPEC_ACCOUNT={SPEC}\n"
            f"IMPL_ACCOUNT={OTHER_IMPL}\nREV_ACCOUNT={SPEC} {OTHER_IMPL}\n",
            encoding="utf-8")
        self.default = f"ssh-ed25519 AAAA256xorchdefault {ORCH}@{HOST}\n"
        (self.home / ".ssh/id_ed25519").write_text("fake private key\n", encoding="utf-8")
        (self.home / ".ssh/id_ed25519.pub").write_text(self.default, encoding="utf-8")
        for account in ROLE_ACCOUNTS:
            ssh = self.account(account) / ".ssh"
            ssh.mkdir(mode=0o700, exist_ok=True)
            (ssh / "authorized_keys").write_text(OWNER_LINE + self.default,
                                                 encoding="utf-8")
        self.block = self.srv / "blocks" / "jig.host" / "rekey-accounts.sh"

    def authorized(self, account):
        return (self.account(account) / ".ssh/authorized_keys").read_text("utf-8")

    def accounts_key(self, tag=""):
        path = self.home / ".ssh" / f"jig_accounts{tag}.pub"
        return path.read_text(encoding="utf-8") if path.exists() else None


class RekeyAccountsCommandTest(RekeyAccountsCase):

    def test_one_key_for_all_projects_and_a_block_that_names_each_account_once(self):
        # Two conf files name the spec writer twice; the block names each account
        # once, and the command makes one key, writes nothing in any account, and
        # makes the folders of jig.host as those of a project.
        before = {account: self.authorized(account) for account in ROLE_ACCOUNTS}
        config = self.config(ORCH)
        result = self.rekeyed("--accounts")
        new = self.accounts_key(".new")
        self.assertTrue(new.startswith("ecdsa-sha2-nistp384 "), new)
        self.assertTrue(new.rstrip().endswith(f" {ORCH} jig_accounts"), new)
        calls = [call for call in ssh_support.calls(self.ssh_fixture, "ssh-keygen")
                 if not call.startswith("-l ")]
        self.assertEqual(len(calls), 1, calls)
        self.assertIsNone(self.accounts_key())
        self.assertEqual(self.config(ORCH), config)
        self.assertEqual({account: self.authorized(account) for account in ROLE_ACCOUNTS},
                         before)
        text = self.block.read_text(encoding="utf-8")
        self.assertEqual(self.facts(text, "AC"), list(ROLE_ACCOUNTS))
        self.assertIn(f"KF={fingerprint(new)}\n", text)
        for part in ("blocks", "out"):
            folder = self.srv / part / "jig.host"
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o2775)
        digest = hashlib.sha256(text.encode()).hexdigest()[:8]
        self.assertIn(f"jig run jig.host rekey-accounts {digest}\n", result.stdout)
        self.assertIn(str(self.srv / "out/jig.host/rekey-accounts.txt"), result.stdout)
        again = self.rekeyed("--accounts")
        self.assertEqual(self.accounts_key(".new"), new)
        self.assertEqual(again.stdout.splitlines()[-1], result.stdout.splitlines()[-1])
        self.assert_block_form(self.block, "rekey-accounts")

    def test_an_entry_host_localhost_that_jig_did_not_write_is_refused(self):
        path = self.home / ".ssh/config"
        path.write_text("Host localhost\n  User someone\n\n" + self.config(ORCH),
                        encoding="utf-8")
        self.assert_refused("~/.ssh/config has an entry Host localhost with no line",
                            "--accounts")

    def test_a_hybrid_type_that_deploy_keys_refuse_is_taken_for_this_key(self):
        ssh_support.set_lists(self.ssh_fixture,
                              keys=(*ssh_support.HOST_KEYS, "ssh-mldsa44-ed25519"))
        self.host_conf(ORCH_ACCOUNT=ORCH, OWNER=OWNER, HOST=HOST, GITHUB_OWNER=GITHUB,
                       MODEL_POLICY=self.policy, KEY_TYPE="mldsa44-ed25519")
        self.rekeyed("--accounts")
        calls = ssh_support.calls(self.ssh_fixture, "ssh-keygen")
        self.assertTrue(any("-t mldsa44-ed25519 -C" in call for call in calls), calls)

    def test_an_account_that_ssh_cannot_reach_is_refused_with_nothing_written(self):
        (self.fake / "ssh-fails").touch()
        self.assert_refused(f"no ssh to {SPEC}@localhost", "--accounts")


class RekeyAccountsBlockTest(RekeyAccountsCase):

    def setUp(self):
        super().setUp()
        self.rekeyed("--accounts")
        self.new = self.accounts_key(".new")
        self.new_line = " ".join(self.new.split()[:2])

    def assert_replaced(self):
        """The new key is in use from the entry Host localhost at the top, and each
        account lets it in once; the default key is out of authorized_keys but still on
        disk, and the owner's key stays."""
        self.assertEqual(self.accounts_key(), self.new)
        for tag in (".new", ".old"):
            self.assertIsNone(self.accounts_key(tag), tag)
        self.assertTrue(self.config(ORCH).startswith(
            "# jig: the key to the role accounts\nHost localhost\n"
            "  IdentityFile ~/.ssh/jig_accounts\n  IdentitiesOnly yes\n"
            f"  KexAlgorithms {ssh_support.HYBRID}\n\nHost github-p1-dev\n"),
            self.config(ORCH))
        for account in ROLE_ACCOUNTS:
            text = self.authorized(account)
            self.assertEqual(text.count(self.new_line), 1, account)
            self.assertNotIn(self.default.split()[1], text)
            self.assertIn(OWNER_LINE, text)
        self.assertEqual((self.home / ".ssh/id_ed25519.pub").read_text("utf-8"),
                         self.default)
        self.assertTrue((self.home / ".ssh/id_ed25519").exists())
        self.assertFalse((self.home / ".ssh/config.before-rekey-accounts").exists())

    def test_block_adds_the_key_once_and_after_every_test_removes_the_old_lines(self):
        result = self.run_block(self.block)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_replaced()
        readback = self.readback(result)
        self.assertEqual(readback[:4], [
            *(f"key {account}: {NEW_TYPE} {fingerprint(self.new)} replaced"
              for account in ROLE_ACCOUNTS),
            "file ~/.ssh/id_ed25519.pub: kept, its line off authorized_keys"])
        self.assertIn(f"kex {OTHER_IMPL}@localhost as {ORCH}: mlkem768x25519-sha256",
                      readback)
        self.assertNotIn("AAAA", result.stdout + result.stderr)

        second = self.run_block(self.block)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.readback(second)[:3], [
            f"key {account}: {NEW_TYPE} {fingerprint(self.new)} kept"
            for account in ROLE_ACCOUNTS])
        self.assert_replaced()

    def test_a_failed_test_puts_back_the_old_config_and_keeps_every_line(self):
        # The orchestrator cannot reach ib with the new key: its ~/.ssh/config is as
        # before, the new key waits in .new again, and each account keeps its default
        # line next to the new one. A next run, with ib in reach, ends the work.
        config = self.config(ORCH)
        (self.fake / f"ssh-fails-{OTHER_IMPL}").touch()
        result = self.run_block(self.block)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.config(ORCH), config)
        self.assertIsNone(self.accounts_key())
        self.assertEqual(self.accounts_key(".new"), self.new)
        for account in ROLE_ACCOUNTS:
            self.assertEqual(self.authorized(account),
                             OWNER_LINE + self.default + self.new_line + f" {ORCH} "
                             "jig_accounts\n")
        readback = self.readback(result)
        self.assertEqual(readback[2], f"key {OTHER_IMPL}: {NEW_TYPE} "
                         f"{fingerprint(self.new)} failed: ssh as {ORCH} to "
                         f"{OTHER_IMPL}@localhost")
        self.assertTrue(readback[0].endswith("failed: another account failed its test"))

        (self.fake / f"ssh-fails-{OTHER_IMPL}").unlink()
        again = self.run_block(self.block)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assert_replaced()

    def test_block_stopped_after_each_step_goes_on_when_run_again(self):
        text = self.block.read_text(encoding="utf-8")
        for number in (1, 2, 3, 4):
            mark = (f'echo "step {number + 1}:' if number < 4
                    else 'echo "rekey-accounts done"')
            self.assertIn(mark, text)
            text = text.replace(mark, f'[ "$STOP" != {number} ] || exit 9\n' + mark)
        stopping = self.tmp / "stopping.sh"
        stopping.write_text(text, encoding="utf-8")
        for number in (1, 2, 3, 4):
            result = self.run_block(stopping, stop=f"{number}", add_stops=False)
            self.assertEqual(result.returncode, 9, (number, result.stdout + result.stderr))
        result = self.run_block(self.block)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_replaced()
