"""The ssh settings of the host: the type of each key that jig makes.

The host config /srv/jig/host.conf, or the one under JIG_SRV, holds one KEY=value per
line, with spaces allowed around the = and a line that starts with # as a comment, as
jig new reads it. KEY_TYPE names the type of each ssh key that jig makes, as a value
of KEY_TYPES below. With no KEY_TYPE the type is ed25519, the only type jig made before
the key existed.

A command that makes a key checks the value before it changes anything, so a bad value
stops it with nothing done. Each problem is an SshError whose message is the one line
for the person who runs the command.
"""

import os
import pathlib
import subprocess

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
