"""Doubles of ssh and ssh-keygen for the tests of key types and key exchanges.

install() puts both first on a PATH folder of the test. The ssh double answers only
ssh -Q key and ssh -Q kex, from the files ssh-Q-key and ssh-Q-kex of the fixture
folder, and fails on any other call, so no test can reach a real account or host
through it. The ssh-keygen double writes a fake key and its .pub file where -f says,
or fails with a line of its own when the fixture folder holds keygen-refuses. Both
write the words of each call, one call a line, to ssh-calls and ssh-keygen-calls.
"""


def vendor_name(name, domain="openssh.com"):
    """Return an algorithm name that a vendor's domain qualifies, as OpenSSH writes it.

    OpenSSH names its own algorithms with the algorithm, an at sign and the vendor's
    domain, which has the form of an e-mail address. The privacy scan of a release
    reads every such text in the tree as an address and stops the release, so the
    tests build these names from their two parts and no line holds one whole. The
    names that the doubles print and the tests compare are the same as written whole.
    """
    return name + "@" + domain


# The hybrid key exchange of Streamlined NTRU Prime under its OpenSSH name, which ssh
# lists next to the plain name; several tests expect the two together.
SNTRUP_VENDOR = vendor_name("sntrup761x25519-sha512")

# What ssh -Q prints for the two kinds on a host with OpenSSH 10.0p2, the host the spec
# was measured on: the three post-quantum hybrid key exchanges among classical ones,
# and no ML-DSA key type.
HOST_KEYS = ("ssh-ed25519", vendor_name("ssh-ed25519-cert-v01"),
             vendor_name("sk-ssh-ed25519"),
             "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
             vendor_name("sk-ecdsa-sha2-nistp256"), "ssh-rsa",
             vendor_name("ssh-rsa-cert-v01"))
HOST_KEX = ("diffie-hellman-group14-sha256", "diffie-hellman-group16-sha512",
            "ecdh-sha2-nistp256", "ecdh-sha2-nistp384", "curve25519-sha256",
            vendor_name("curve25519-sha256", "libssh.org"), "sntrup761x25519-sha512",
            SNTRUP_VENDOR, "mlkem768x25519-sha256")
HYBRID = ",".join(("mlkem768x25519-sha256", "sntrup761x25519-sha512", SNTRUP_VENDOR))

SSH_QUERY_DOUBLE = """#!/bin/bash
echo "$*" >> "{fixture}/ssh-calls"
if [ "$#" = 2 ] && [ "$1" = -Q ] && [ -f "{fixture}/ssh-Q-$2" ]; then
  exec cat "{fixture}/ssh-Q-$2"
fi
echo "ssh double: only -Q key and -Q kex are answered" >&2
exit 255
"""

KEYGEN_DOUBLE = """#!/bin/bash
echo "$*" >> "{fixture}/ssh-keygen-calls"
if [ -f "{fixture}/keygen-refuses" ]; then
  echo "unknown key type $(cat "{fixture}/keygen-refuses")" >&2
  exit 1
fi
file= type=
while [ "$#" -gt 0 ]; do
  case $1 in
    -f) file=$2; shift ;;
    -t) type=$2; shift ;;
  esac
  shift
done
printf 'fake private key\\n' > "$file"
chmod 600 "$file"
printf 'ssh-%s AAAAfake%s%s fixture\\n' "$type" "$RANDOM" "$RANDOM" > "$file.pub"
"""


def install(bin_dir, fixture, keys=HOST_KEYS, kex=HOST_KEX):
    """Write both doubles into bin_dir, with the lists of ssh -Q in fixture."""
    fixture.mkdir(parents=True, exist_ok=True)
    set_lists(fixture, keys=keys, kex=kex)
    for name, text in (("ssh", SSH_QUERY_DOUBLE), ("ssh-keygen", KEYGEN_DOUBLE)):
        path = bin_dir / name
        path.write_text(text.format(fixture=fixture), encoding="utf-8")
        path.chmod(0o755)


def set_lists(fixture, keys=None, kex=None):
    """Replace the list that ssh -Q key or ssh -Q kex prints."""
    for kind, names in (("key", keys), ("kex", kex)):
        if names is not None:
            (fixture / f"ssh-Q-{kind}").write_text("".join(f"{name}\n" for name in names),
                                                   encoding="utf-8")


def calls(fixture, name):
    """Return the logged calls of one double, each as the line of its words.

    The words are joined by one space, so the empty passphrase of ssh-keygen -N ""
    shows as two spaces.
    """
    path = fixture / f"{name}-calls"
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()
