"""The work of jig rekey inside one account: its key files and its ssh.

jig rekey replaces the deploy keys of a project, and the key that the
orchestrator uses to reach the other role accounts. Each change in an
account is a step of this module, run in that account and as it: jig
rekey sends the text to each account over ssh, and the two blocks of
jig rekey hold a copy that they send the same way. So it imports
nothing from jig's tree, and no line is longer than a block line may
be. The first word names the step. A step prints its result on
stdout; a failure prints one line on stderr and exits 1.

The files of a key NAME are ~/.ssh/NAME and ~/.ssh/NAME.pub. The new
key waits in NAME.new until the block puts it in use. While the block
replaces a key, the old one is kept as NAME.old, so a failed test can
put it back. A fingerprint is the SHA256 form of ssh-keygen -l. A key
type is a value of KEY_TYPE of host.conf, such as ed25519 or rsa-3072.

Each step first looks at what an earlier run did and keeps it, so a
block that stopped can run again from the start.
"""

import glob
import os
import subprocess
import sys
import tempfile

SSH = os.path.expanduser("~/.ssh")
CONFIG = os.path.join(SSH, "config")
# The copy of ~/.ssh/config from before the first change of a deploy
# key's Host entry. It is made once and never replaced, so it keeps
# the entry as jig wrote it before any rekey.
DEPLOY_COPY = CONFIG + ".before-rekey"
# The copy of ~/.ssh/config from the start of one replacement of the
# key to the role accounts. It exists only while that replacement
# runs, so its presence also says that one is under way.
ACCOUNTS_COPY = CONFIG + ".before-rekey-accounts"
ACCOUNTS_KEY = "jig_accounts"
# The line above the entry Host localhost that jig writes. An entry
# without it is not jig's, and jig rekey leaves it alone.
LOCAL_MARK = "# jig: the key to the role accounts"
PARTS = ("", ".pub")


def fail(text):
    print(text, file=sys.stderr, flush=True)
    sys.exit(1)


def key_path(name, tag="", part=""):
    return os.path.join(SSH, name + tag + part)


def shown(path):
    """The path as the person reads it, from the home folder."""
    home = os.path.expanduser("~")
    if path.startswith(home + os.sep):
        return "~" + path[len(home):]
    return path


def type_name(algorithm, bits):
    """The KEY_TYPE value of a key, from its ssh name and size."""
    if algorithm == "ssh-ed25519":
        return "ed25519"
    if algorithm.startswith("ecdsa-sha2-nistp"):
        return "ecdsa-p" + algorithm[len("ecdsa-sha2-nistp"):]
    if algorithm == "ssh-rsa":
        return f"rsa-{bits}"
    if algorithm.startswith("ssh-"):
        return algorithm[len("ssh-"):]
    return algorithm


def public_words(path):
    """The type and the key of a public key file, as two words."""
    with open(path, encoding="utf-8") as stream:
        words = stream.read().split()
    if len(words) < 2:
        fail(f"{shown(path)} holds no public key")
    return words[0], words[1]


def describe(path):
    """Return the key type and fingerprint of a .pub file, or None."""
    if not os.path.exists(path):
        return None
    run = subprocess.run(
        ["ssh-keygen", "-l", "-E", "sha256", "-f", path],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        errors="replace", check=False)
    words = run.stdout.split()
    if run.returncode != 0 or len(words) < 2:
        fail(f"ssh-keygen -l cannot read {shown(path)}")
    return type_name(public_words(path)[0], words[0]), words[1]


def read_lines(path):
    try:
        with open(path, encoding="utf-8") as stream:
            return stream.read().splitlines(keepends=True)
    except FileNotFoundError:
        return None


def write_lines(path, lines):
    """Replace a file at once, keeping its mode; ssh needs 600."""
    try:
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        mode = 0o600
    folder = os.path.dirname(path)
    descriptor, temporary = tempfile.mkstemp(prefix=".rekey.",
                                             dir=folder)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write("".join(lines))
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except OSError:
        os.unlink(temporary)
        raise


def first_word(line):
    words = line.split()
    return words[0].lower() if words else ""


def entry(lines, host):
    """Return the first and the end line of the entry Host host.

    The end leaves out the blank and comment lines at the bottom: they
    stand above the next entry and belong to it. None when there is no
    such entry.
    """
    for start, line in enumerate(lines):
        if line.split() == ["Host", host]:
            break
    else:
        return None
    end = start + 1
    while end < len(lines) and first_word(lines[end]) not in (
            "host", "match"):
        end += 1
    while end > start + 1 and (not lines[end - 1].strip()
                               or lines[end - 1].lstrip()
                               .startswith("#")):
        end -= 1
    return start, end


def identity_files(lines, span):
    """The files that the IdentityFile lines of an entry name."""
    home = os.path.expanduser("~")
    found = []
    for line in lines[span[0] + 1:span[1]]:
        words = line.split()
        if first_word(line) == "identityfile" and len(words) > 1:
            found.append(os.path.expanduser(
                words[1].replace("%d", home)))
    return found


def deploy_stanza(alias, name, kex):
    """The Host entry of a deploy key, as jig new-account writes it."""
    return [f"Host {alias}\n", "  HostName github.com\n",
            "  User git\n", f"  IdentityFile ~/.ssh/{name}\n",
            "  IdentitiesOnly yes\n",
            "  StrictHostKeyChecking accept-new\n",
            f"  KexAlgorithms {kex}\n"]


def new_key(name, key_type, under_way):
    """Return the fingerprint of the waiting new key of name, or None.

    The new key is NAME.new, or, while a block replaces the key, the
    key in use. One of another type is refused: the block of an earlier
    run can have put it on GitHub already, so it is not replaced
    silently.
    """
    new_pub = key_path(name, ".new", ".pub")
    if os.path.exists(new_pub):
        found, place = describe(new_pub), name + ".new"
    elif under_way:
        found, place = describe(key_path(name, "", ".pub")), name
    elif os.path.exists(key_path(name, ".new")):
        fail(f"~/.ssh/{name}.new has no file .pub; remove it or "
             "make the .pub")
    else:
        return None
    if found is None:
        fail(f"~/.ssh/{place} is missing")
    if found[0] != key_type:
        fail(f"~/.ssh/{place} is {found[0]}, not KEY_TYPE={key_type}; "
             "the block of an earlier run can have put it on GitHub")
    return found[1]


def make_key(name, key_type, words, comment):
    """Make NAME.new of key_type, or keep the one that waits."""
    under_way = under_way_for(name)
    found = new_key(name, key_type, under_way)
    if found:
        return found, "kept"
    made = subprocess.run(
        ["ssh-keygen", "-q", "-N", "", *words.split(), "-C", comment,
         "-f", key_path(name, ".new")],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        errors="replace", check=False)
    if made.returncode != 0:
        # A newer key type can be in jig's table before ssh-keygen of
        # this host knows its words; nothing else has changed yet.
        lines = made.stderr.strip().splitlines()
        fail(f"ssh-keygen {words}: "
             f"{lines[-1] if lines else f'exit {made.returncode}'}")
    return describe(key_path(name, ".new", ".pub"))[1], "made"


def under_way_for(name):
    """Whether a block is between its first change and its end."""
    if os.path.exists(key_path(name, ".old", ".pub")):
        return True
    return name == ACCOUNTS_KEY and os.path.exists(ACCOUNTS_COPY)


def deploy_name(repo):
    return repo.replace("-", "_") + "_deploy"


def check_deploy(key_type, repos):
    """Yield each repo with a deploy key here, after its checks."""
    lines = read_lines(CONFIG) or []
    for repo in repos:
        name, alias = deploy_name(repo), f"github-{repo}"
        key = key_path(name)
        span = entry(lines, alias)
        has_file = any(os.path.exists(key_path(name, "", part))
                       for part in PARTS)
        if span is None and not has_file:
            continue
        if span is None:
            fail(f"~/.ssh/{name} has no Host entry {alias}, so jig did "
                 "not make it")
        files = identity_files(lines, span)
        if files != [key]:
            named = ", ".join(shown(path) for path in files) or "no file"
            fail(f"Host entry {alias} names {named}, not ~/.ssh/{name}, "
                 "so jig did not make it")
        for part in PARTS:
            if not os.path.exists(key_path(name, "", part)):
                fail(f"Host entry {alias} names ~/.ssh/{name}, but "
                     f"~/.ssh/{name}{part} is missing")
        new_key(name, key_type, under_way_for(name))
        yield repo, name


def check_local():
    """Refuse an entry Host localhost that jig did not write."""
    lines = read_lines(CONFIG) or []
    span = entry(lines, "localhost")
    if span and (span[0] == 0
                 or lines[span[0] - 1].strip() != LOCAL_MARK):
        fail("~/.ssh/config has an entry Host localhost with no line "
             f"{LOCAL_MARK!r} above it, so jig did not write it")


def step_check(key_type, *repos):
    """Check the deploy keys of repos; print each that is here."""
    for repo, _ in check_deploy(key_type, repos):
        print("key", repo)


def step_make(key_type, words, account, *repos):
    """Make the new key of each deploy key here; print each."""
    for repo, name in list(check_deploy(key_type, repos)):
        found, word = make_key(name, key_type, words,
                               f"{account} {repo}")
        print("key", repo, key_type, found, word)


def step_check_accounts(key_type):
    check_local()
    new_key(ACCOUNTS_KEY, key_type, under_way_for(ACCOUNTS_KEY))
    print("ok")


def step_make_accounts(key_type, words, account):
    check_local()
    found, word = make_key(ACCOUNTS_KEY, key_type, words,
                           f"{account} {ACCOUNTS_KEY}")
    print("key", key_type, found, word)


def step_state(name, want):
    """Print where the replacement of a key stands.

    kept: the key in use has the fingerprint want, and no replacement
    is under way. ready: the new key waits in NAME.new. moved: the new
    key is in use and the old one is NAME.old. After ready and moved
    come the type and the fingerprint of the old key, or none none.
    """
    current = describe(key_path(name, "", ".pub"))
    new = describe(key_path(name, ".new", ".pub"))
    old = describe(key_path(name, ".old", ".pub"))
    under_way = under_way_for(name)
    if not under_way and current and current[1] == want:
        print("kept")
        return
    if current and current[1] == want and under_way:
        print("moved", *(old or ("none", "none")))
        return
    if new and new[1] == want:
        print("ready", *(old or current or ("none", "none")))
        return
    fail(f"no file of ~/.ssh/{name} has the fingerprint {want}")


def step_pub(name, tag):
    """Print the type and key of a public key file, never its comment."""
    print(*public_words(key_path(name, tag, ".pub")))


def move_files(name):
    """Put NAME.new in use and keep the old key as NAME.old.

    Both old files are linked before a new one is renamed over them,
    so the name always holds a whole key, and NAME.old.pub says that a
    replacement is under way from the first rename on.
    """
    for part in PARTS:
        live, new = key_path(name, "", part), key_path(name, ".new", part)
        old = key_path(name, ".old", part)
        if (not os.path.exists(old) and os.path.exists(live)
                and os.path.exists(new)
                and not os.path.samefile(live, new)):
            os.link(live, old)
    for part in PARTS:
        live, new = key_path(name, "", part), key_path(name, ".new", part)
        if os.path.exists(new):
            # A rename between two links of one file changes nothing,
            # so a link left by an earlier stop is removed instead.
            if os.path.exists(live) and os.path.samefile(live, new):
                os.unlink(new)
            else:
                os.replace(new, live)


def files_back(name, want):
    """Put the old key back in use, and the new one back to NAME.new."""
    live_pub = describe(key_path(name, "", ".pub"))
    if live_pub is None or live_pub[1] != want:
        return
    # Both links first, as in move_files, so that the new key is never
    # without its files.
    for part in PARTS:
        live, new = key_path(name, "", part), key_path(name, ".new", part)
        if (os.path.exists(key_path(name, ".old", part))
                and os.path.exists(live) and not os.path.exists(new)):
            os.link(live, new)
    for part in PARTS:
        live, new = key_path(name, "", part), key_path(name, ".new", part)
        old = key_path(name, ".old", part)
        if os.path.exists(old):
            os.replace(old, live)
        elif os.path.exists(live) and not os.path.exists(new):
            # There was no old key: the name goes back to no key.
            os.replace(live, new)


def copy_once(path):
    """Copy ~/.ssh/config to path unless path exists already."""
    lines = read_lines(CONFIG)
    if lines is None:
        return
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600)
    except FileExistsError:
        return
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write("".join(lines))


def step_point(name, alias, kex):
    """Put the new deploy key in use, and its Host entry in the form of
    this jig, with the key exchanges of kex."""
    copy_once(DEPLOY_COPY)
    move_files(name)
    lines = read_lines(CONFIG) or []
    span = entry(lines, alias)
    if span is None:
        fail(f"~/.ssh/config has no Host entry {alias}")
    stanza = deploy_stanza(alias, name, kex)
    if lines[span[0]:span[1]] == stanza:
        print(f"entry {alias} kept")
        return
    lines[span[0]:span[1]] = stanza
    write_lines(CONFIG, lines)
    print(f"entry {alias} made")


def step_back(name, alias, want):
    """After a failed test: the old deploy key in use again, and its
    Host entry as the copy holds it."""
    files_back(name, want)
    copy = read_lines(DEPLOY_COPY)
    lines = read_lines(CONFIG) or []
    span = entry(lines, alias)
    old = entry(copy, alias) if copy else None
    if span is None or old is None:
        print(f"entry {alias} kept: no copy of it")
        return
    if lines[span[0]:span[1]] != copy[old[0]:old[1]]:
        lines[span[0]:span[1]] = copy[old[0]:old[1]]
        write_lines(CONFIG, lines)
    print(f"entry {alias} back")


def step_drop(name):
    """After a passed test, remove the old key files."""
    for part in PARTS:
        path = key_path(name, ".old", part)
        if os.path.exists(path):
            os.unlink(path)
    print(f"old {name} removed")


def local_stanza(kex):
    return [LOCAL_MARK + "\n", "Host localhost\n",
            f"  IdentityFile ~/.ssh/{ACCOUNTS_KEY}\n",
            "  IdentitiesOnly yes\n", f"  KexAlgorithms {kex}\n", "\n"]


def step_point_accounts(kex):
    """Put the new key to the accounts in use, from an entry Host
    localhost at the top of ~/.ssh/config: ssh takes the first value
    it finds, so no later entry can name another key."""
    if not under_way_for(ACCOUNTS_KEY):
        # The copy is of this replacement only: a failed test puts
        # back the file as it was just before it.
        lines = read_lines(CONFIG)
        if lines is not None:
            write_lines(ACCOUNTS_COPY, lines)
        else:
            write_lines(ACCOUNTS_COPY, [])
    move_files(ACCOUNTS_KEY)
    lines = read_lines(CONFIG) or []
    span = entry(lines, "localhost")
    rest = list(lines)
    if span:
        first, end = span
        if first and rest[first - 1].strip() == LOCAL_MARK:
            first -= 1
        while end < len(rest) and not rest[end].strip():
            end += 1
        rest[first:end] = []
    wanted = local_stanza(kex) + rest
    if wanted == lines:
        print("entry localhost kept")
        return
    write_lines(CONFIG, wanted)
    print("entry localhost made")


def step_back_accounts(want):
    """After a failed test: the old key and ~/.ssh/config back."""
    if not under_way_for(ACCOUNTS_KEY):
        print("entry localhost kept: nothing under way")
        return
    files_back(ACCOUNTS_KEY, want)
    copy = read_lines(ACCOUNTS_COPY)
    if copy is not None:
        write_lines(CONFIG, copy)
        os.unlink(ACCOUNTS_COPY)
    print("entry localhost back")


def step_drop_accounts():
    step_drop(ACCOUNTS_KEY)
    if os.path.exists(ACCOUNTS_COPY):
        os.unlink(ACCOUNTS_COPY)


def authorized():
    return os.path.join(SSH, "authorized_keys")


def step_authorize(kind, key, comment):
    """Add the key to ~/.ssh/authorized_keys, once."""
    path = authorized()
    lines = read_lines(path) or []
    if any(key in line.split() for line in lines):
        print("kept")
        return
    os.makedirs(SSH, mode=0o700, exist_ok=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines.append(f"{kind} {key} {comment}\n")
    write_lines(path, lines)
    print("made")


def step_unauthorize(*keys):
    """Remove each line of these keys; print each key removed."""
    path = authorized()
    lines = read_lines(path)
    if lines is None:
        return
    keep = [line for line in lines
            if not set(line.split()) & set(keys)]
    for key in keys:
        if any(key in line.split() for line in lines):
            print("removed", key)
    if keep != lines:
        write_lines(path, keep)


def step_others(new):
    """Print each public key file here but the new key: path and key."""
    for path in sorted(glob.glob(os.path.join(SSH, "*.pub"))):
        # A file that holds no key grants no access to remove.
        try:
            with open(path, encoding="utf-8") as stream:
                words = stream.read().split()
        except (OSError, UnicodeDecodeError):
            continue
        if len(words) > 1 and words[1] != new:
            print(shown(path), words[1])


STEPS = {"check": step_check, "make": step_make,
         "check-accounts": step_check_accounts,
         "make-accounts": step_make_accounts, "state": step_state,
         "pub": step_pub, "point": step_point, "back": step_back,
         "drop": step_drop, "point-accounts": step_point_accounts,
         "back-accounts": step_back_accounts,
         "drop-accounts": step_drop_accounts,
         "authorize": step_authorize, "unauthorize": step_unauthorize,
         "others": step_others}


def main(argv):
    if not argv or argv[0] not in STEPS:
        fail(f"no such step: {' '.join(argv[:1]) or 'none'}")
    try:
        STEPS[argv[0]](*argv[1:])
    except TypeError as error:
        fail(f"{argv[0]}: {error}")
    except OSError as error:
        fail(f"{argv[0]}: {error.strerror}: "
             f"{shown(error.filename or '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
