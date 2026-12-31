"""What jig's tools share: the conf file, the refusal, git, and the running units.

Most tools import this module for the reader of the conf file and the refusal, and some
for the git helpers. It hands those on from the worker script of jig start, so that
every tool reads a conf file, words a refusal and runs git the same way.

jig status, jig wait and jig cat, which run in the orchestrator's account, use the rest:
a running unit is a lock that jig start took in the lock directory. The lock names the
session and its start, and the file beside it holds the expected minutes. The worker
accounts are reached only by ssh, through JIG_SSH, as jig start reaches them; without
JIG_SSH, by ssh with the key exchanges of JIG_KEX in the host config (lib/jig_ssh.py),
and a JIG_KEX that ssh cannot use is a refusal.
"""

import datetime
import os
import pathlib
import re
import shlex
import subprocess

import jig_files
import jig_load
import jig_ssh

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKER_SCRIPT = ROOT / "libexec" / "jig-start-worker"

# The worker script is the one place for the conf file and the lock, as in jig start.
worker = jig_load.load_script(WORKER_SCRIPT)

Refused = worker.Refused
refuse = worker.refuse
git = worker.git
git_out = worker.git_out
last_line = worker.last_line
read_conf = worker.read_conf
PROJECT = worker.PROJECT
UNIT_ID = worker.UNIT_ID

# The account whose screen and some files can show reference text, as it alone reads
# the reference. A conf file may name another spec account; this one is refused in
# every project all the same.
SPEC_ACCOUNT = "specwriter"
# The implementer account of a conf file that names none, as the conf template writes it.
DEFAULT_IMPL_ACCOUNT = "implementer"

SSH_TIMEOUT_SECONDS = 60


class Unit:
    """One running unit, as its lock describes it."""

    def __init__(self, project, account, session, role, unit, start, expected):
        self.project = project
        self.account = account
        self.session = session
        self.role = role
        self.unit = unit
        self.start = start
        self.expected = expected

    @property
    def lock(self):
        return worker.lock_path(self.project, self.account)


def setting(name, default):
    """Return the number of seconds that the environment variable name sets, else default.

    Tests set short times this way. A value that is not a positive number is refused,
    so that a mistyped value stops the tool at its start instead of changing its timing.
    """
    text = os.environ.get(name)
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        value = 0.0
    if value <= 0:
        raise Refused(f"refused: setting: {name} must be a positive number of seconds, "
                      f"not {text}")
    return value


def lock_dir():
    """Return the directory of every lock: the parent of any lock path."""
    return worker.lock_path("project", "account").parent


def accounts(conf):
    """Return every account the conf file names for a role."""
    named = []
    for key in worker.ROLE_KEYS.values():
        named.extend(conf.get(key, "").split())
    return list(dict.fromkeys(named))


def implementer_accounts(conf):
    """Return the implementer accounts of a project, in the order of IMPL_ACCOUNT.

    The key may name more than one account, so that two implementer units of one
    project run at once, one in each. A conf file without the key means the one
    account implementer, the name that the conf template gives.
    """
    return worker.role_accounts(conf, "impl") or [DEFAULT_IMPL_ACCOUNT]


def is_spec_account(conf, account):
    return account == SPEC_ACCOUNT or account in worker.role_accounts(conf, "spec")


def _read_lock(path):
    values = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def read_expected(lock):
    """Return the expected minutes beside the lock, or None when the file is missing or
    holds no whole number above 0."""
    try:
        text = worker.expected_path(lock).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() and int(text) > 0 else None


def write_expected(lock, minutes):
    """Put new expected minutes beside the lock, in the place of the old value.

    The old file belongs to the worker account that took the lock, while jig wait runs
    in the orchestrator's. So the value goes into a temporary file in the lock directory,
    and a rename puts it over the old one: that needs write access to the directory
    only, not to the old file, and a reader never sees a half-written value. The name of
    the temporary file starts with a dot, so it is never taken for a lock.
    """
    # Group-readable, as jig start leaves it, for the tools of the other accounts.
    jig_files.replace_file(worker.expected_path(lock), f"{minutes}\n", mode=0o664)


def _parse_start(text):
    try:
        start = datetime.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return start if start.tzinfo else start.astimezone()


def running_units(project):
    """Return the units the locks of a project describe, in the order of their names."""
    session_form = re.compile(rf"{re.escape(project)}-({'|'.join(worker.ROLE_KEYS)})-"
                              rf"({UNIT_ID.pattern})")
    units = []
    directory = lock_dir()
    if not directory.is_dir():
        return units
    for lock in sorted(directory.glob(f"{project}-*")):
        # Beside each lock lie the expected minutes and the mark of the context lines
        # that jig wait sent; neither is a lock.
        if lock.name.endswith((".expected", ".ctx")) or not lock.is_file():
            continue
        values = _read_lock(lock)
        matched = session_form.fullmatch(values.get("session", ""))
        if not matched:
            continue
        account = lock.name[len(project) + 1:]
        units.append(Unit(project, account, values["session"], matched[1], matched[2],
                          _parse_start(values.get("start")), read_expected(lock)))
    return units


def origin_view(clone, branch, timeout=None):
    """Fetch the branch of origin into a ref of jig wait's own; return that ref, or None
    when the fetch fails or takes longer than timeout seconds.

    jig wait and the watcher of jig orch fetch here while jig batch runs jig start, jig
    close or jig report, which fetch in the same clone. Two fetches that move
    refs/remotes/origin/<branch> at the same time make the second one fail with "cannot
    lock ref", and a command that loses refuses and stops the batch. So this fetch
    writes neither that ref nor FETCH_HEAD: the empty --refmap keeps git from also
    moving the remote-tracking ref through the remote's fetch mapping.
    """
    own = f"refs/jig-wait/{branch}"
    try:
        fetched = subprocess.run(
            ["git", "-C", str(clone), "fetch", "-q", "--no-write-fetch-head",
             "--no-auto-maintenance", "--refmap=", "origin", f"+refs/heads/{branch}:{own}"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return own if fetched.returncode == 0 else None


def remote_command(account, words):
    try:
        ssh = jig_ssh.ssh_command()
    except jig_ssh.SshError as error:
        raise Refused(f"refused: ssh: {error}") from None
    return [*ssh, f"{account}@localhost", shlex.join(words)]


def run_remote(account, words):
    """Run a command in a worker account; return its exit code and output.

    ssh gives 255 when it cannot reach the account, and so does this on a timeout.
    """
    try:
        result = subprocess.run(remote_command(account, words), stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, errors="replace",
                                timeout=SSH_TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        return 255, "", "timed out"
    except OSError as error:
        return 255, "", str(error)
    return result.returncode, result.stdout, result.stderr


def session_state(account, session):
    """Return live, ended or unreachable for a tmux session in a worker account."""
    code, _, _ = run_remote(account, ["tmux", "has-session", "-t", f"={session}"])
    if code == 0:
        return "live"
    return "unreachable" if code == 255 else "ended"
