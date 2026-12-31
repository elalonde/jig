"""The ssh settings of the host: the type of each key and the key exchange of each link.

The host config /srv/jig/host.conf, or the one under JIG_SRV, holds one KEY=value per
line, with spaces allowed around the = and a line that starts with # as a comment, as
jig new reads it. Two of its keys are read here, and both may be missing:

- KEY_TYPE names the type of each ssh key that jig makes, as a value of KEY_TYPES
  below. With no KEY_TYPE the type is ed25519, the only type jig made before the key
  existed.
- JIG_KEX lists the key exchanges that every ssh connection of jig offers, split by
  commas, in the order of preference. With no JIG_KEX the list is each post-quantum
  hybrid key exchange of HYBRID_KEX that ssh on this host knows. jig hands the list to
  ssh as KexAlgorithms with no +, - or ^ before it, so it replaces the list of ssh
  instead of adding to it: a connection to a server with none of the names fails, and
  never falls back to a classical key exchange, whose recorded traffic a quantum
  computer could later read.

A command that makes a key or sets up ssh checks these before it changes anything, so
a bad value stops it with nothing done. Each problem is an SshError whose message is
the one line for the person who runs the command.

JIG_SSH, when the environment sets it, is the ssh command of jig's tools with any
words of its own, and stays as it is; tests point it at a stand-in. Without it the
command is ssh in batch mode with the key exchanges of JIG_KEX (ssh_command below).
"""

import functools
import os
import pathlib
import shlex
import subprocess
import sys

SRV_ROOT = "/srv/jig"

# How long ssh -Q gets to print its list, in seconds. It reads no network and no file
# of the user, so it answers at once; the limit only keeps a broken ssh from hanging.
QUERY_SECONDS = 30

# Each value of KEY_TYPE: the name of its type in the list of ssh -Q key, the words
# that make such a key after `ssh-keygen -q -N ""`, and whether GitHub documents the
# type for a deploy key. A deploy key of a type that GitHub does not document could be
# refused when the owner adds it, after the key is in use in the account.
#
# The default stays ed25519: an ECDSA or RSA key is no safer against a quantum
# computer, and unlike a key exchange, a signature key protects no traffic that someone
# could record today and break later. No type is for a security key (the -sk types),
# because such a key needs a person at a device each time it signs, and a unit runs
# with no one at the host. No value makes an RSA key smaller than 3072 bits.
KEY_TYPES = {
    "ed25519": ("ssh-ed25519", ("-t", "ed25519"), True),
    "ecdsa-p256": ("ecdsa-sha2-nistp256", ("-t", "ecdsa", "-b", "256"), True),
    "ecdsa-p384": ("ecdsa-sha2-nistp384", ("-t", "ecdsa", "-b", "384"), True),
    "ecdsa-p521": ("ecdsa-sha2-nistp521", ("-t", "ecdsa", "-b", "521"), True),
    "rsa-3072": ("ssh-rsa", ("-t", "rsa", "-b", "3072"), True),
    "rsa-4096": ("ssh-rsa", ("-t", "rsa", "-b", "4096"), True),
    "mldsa44-ed25519": ("ssh-mldsa44-ed25519", ("-t", "mldsa44-ed25519"), False),
    "mldsa87-p384": ("ssh-mldsa87-p384", ("-t", "mldsa87-p384"), False),
}
DEFAULT_KEY_TYPE = "ed25519"

# The post-quantum hybrid key exchanges of OpenSSH, in the order jig prefers them.
# mlkem768x25519-sha256 is the default of OpenSSH from 10.0. The two sntrup761 names
# are one key exchange: OpenSSH 9.9 gave the older @openssh.com name a plain one, and
# GitHub offers it under both.
HYBRID_KEX = ("mlkem768x25519-sha256", "sntrup761x25519-sha512",
              "sntrup761x25519-sha512@openssh.com")


class SshError(Exception):
    """A setting or a list of ssh that a command cannot use; the message says why."""


def srv_root():
    return pathlib.Path(os.environ.get("JIG_SRV") or SRV_ROOT)


def host_value(key):
    """Return the value of key in host.conf, or None when the file or the key is missing.

    The last line of the key counts, as in jig new. A file that exists and cannot be
    read raises SshError, because running with the default would ignore what the owner
    set.
    """
    path = srv_root() / "host.conf"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise SshError(f"cannot read {path}: {getattr(error, 'strerror', None) or error}") \
            from None
    value = None
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, found = line.split("=", 1)
            if name.strip() == key:
                value = found.strip()
    return value


def listed(kind):
    """Return the names that ssh -Q <kind> prints on this host, as a set."""
    try:
        result = subprocess.run(["ssh", "-Q", kind], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, errors="replace",
                                timeout=QUERY_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise SshError(f"ssh -Q {kind} gave no answer in {QUERY_SECONDS} s") from None
    except OSError as error:
        raise SshError(f"cannot run ssh -Q {kind}: {error.strerror}") from None
    if result.returncode != 0:
        raise SshError(f"ssh -Q {kind} exited {result.returncode}")
    return set(result.stdout.split())


def check_key_type(value, deploy):
    """Return the key type to make for the value of KEY_TYPE, None meaning no key.

    deploy is true for a deploy key on GitHub, which also refuses the types that
    GitHub does not document. The words that make the key are KEY_TYPES[type][1].
    """
    value = DEFAULT_KEY_TYPE if value is None else value
    if value not in KEY_TYPES:
        raise SshError(f"KEY_TYPE={value}: not a key type of jig")
    name, _, documented = KEY_TYPES[value]
    if name not in listed("key"):
        raise SshError(f"KEY_TYPE={value}: ssh -Q key on this host does not list {name}")
    if deploy and not documented:
        raise SshError(f"KEY_TYPE={value}: GitHub documents no deploy key of this type")
    return value


def keygen_words(value):
    """Return the words of ssh-keygen that make a key of the checked type value."""
    return list(KEY_TYPES[value][1])


def kex_list(value):
    """Return the key exchanges for the value of JIG_KEX, None meaning no key, as one word.

    The word is the names joined by commas, as KexAlgorithms takes them. A name that
    ssh -Q kex does not list is refused, and so is a list with no name. A name that is
    no hybrid key exchange is taken with a warning on stderr: with it, the owner lets
    the connections to a server that has no hybrid one go on with a classical one.
    """
    known = listed("kex")
    if value is None:
        names = [name for name in HYBRID_KEX if name in known]
    else:
        names = [name.strip() for name in value.split(",") if name.strip()]
    if not names:
        raise SshError("JIG_KEX: no post-quantum hybrid key exchange on this host")
    for name in names:
        if name not in known:
            raise SshError(f"JIG_KEX: ssh -Q kex on this host does not list {name}")
    for name in names:
        if name not in HYBRID_KEX:
            print(f"JIG_KEX: {name} is not a post-quantum hybrid key exchange",
                  file=sys.stderr, flush=True)
    return ",".join(names)


def default_ssh(kex):
    """The ssh command of jig's tools for the list kex: batch mode and that list only.

    In batch mode ssh never stops to ask for a password or a host key, which no one
    would answer.
    """
    return ["ssh", "-o", "BatchMode=yes", "-o", f"KexAlgorithms={kex}"]


@functools.cache
def host_kex():
    """Return the checked list of JIG_KEX of host.conf, read once in each process."""
    return kex_list(host_value("JIG_KEX"))


def ssh_command(kex=None):
    """Return the words of the ssh command: JIG_SSH as it is, or the default for kex.

    With no kex the list is that of host.conf, which is checked at the first call.
    """
    if "JIG_SSH" in os.environ:
        return shlex.split(os.environ["JIG_SSH"])
    return default_ssh(host_kex() if kex is None else kex)
