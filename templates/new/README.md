# Templates of jig new

`jig new <project>` copies `dev/` into the sidecar `<project>-dev` and
`product/` into the product clone `<project>` beside it, and writes
`block.sh.in` as the block for the steps that need the owner. Lint A and the
commit-msg hook of the product are copies of jig's own (`tools/comment-lint.sh`,
`lib/comment_lint.py`, `lib/record_ids.py`, `lib/sibling_clones.py`,
`hooks/commit-msg`), so a fix to jig's lint A reaches every new project.
`lib/sibling_clones.py` is how lint A finds the sidecar beside the product, and
`terms.txt` in it.

`jig new <project> --existing` is for a product repository that exists on
GitHub already, under the GitHub owner of the host config and with the
project's name. It copies `dev/` into the sidecar as above, and writes no file
into the product: no `product/` tree, no lint A files, no CI workflow, no first
product commit and no pre-commit hook. Its block is `block-existing.sh.in`. The
block first checks that the product repository exists and what stands at
`~/ws/src/<project>` in the orchestrator and implementer accounts, and stops
with one line, before any change, when it finds something it may not keep.
Then it makes and pushes only the sidecar repository, adds the read-only
product deploy keys of those two accounts, and in each of them clones the
product, keeps a clone whose origin is already the block's URL, or sets that
URL as the origin of a clone of the same repository. A clone whose origin is a
local repository on the host is repointed only when GitHub holds the same
branches and tags at the same commits; the local repository is never changed.
`jig start` installs the pre-commit hook in each product clone it uses. The
option is explicit because the orchestrator account has no deploy key for the
product before the block runs, so `jig new` cannot test the repository itself.
A run of either form for a project that the other form made keeps what exists.

`product/.github/workflows/ci.yml` is the CI skeleton of the product: a GitHub
Actions workflow that runs `make check` on every push. The first unit after the
kickoff adds the other gates that the project gives to CI.

Beside `blocks/`, `in/` and `out/`, jig new makes `checks/` and
`checks/<project>/` under the srv root, mode 2775, so that they take the group
of the root. A check of an account other than the implementer writes the copy
of its exit file there, and the release step of the implementer reads it.

`product/tools/comment-lint-patterns.txt` is the pattern file of lint A, which
says what lint A refuses in the tests of the product. It holds the process ID
patterns of jig's shared ID module (`PROCESS_ID_PATTERNS` in
`lib/record_ids.py`) as plain lines, and the test of jig new fails when the two
differ. Its control ID part and its language part are empty, so lint A finds no
test file in a new product until the project fills them in. The file explains
its own form at its top.

## Host config

jig new reads the facts of the host from `<srv>/host.conf` (`/srv/jig/host.conf`
unless `JIG_SRV` names another root), so that they never appear in this tree.
The file holds one `KEY=value` per line; `#` starts a comment line. Each value
is a plain word or path, and `JIG_KEX` is a list of names split by commas. When
the file or a needed key is missing, jig new refuses and prints this list.

| Key | Needed | Value | Default |
| --- | --- | --- | --- |
| `OWNER` | yes | the owner's login on this host, who runs the block | |
| `HOST` | yes | this host's name | |
| `GITHUB_OWNER` | yes | the GitHub account that holds the repos | |
| `MODEL_POLICY` | yes | the model policy file the block adds rules to | |
| `ORCH_ACCOUNT` | no | the orchestrator account | `orchestrator` |
| `SPEC_ACCOUNT` | no | the spec writer account | `specwriter` |
| `IMPL_ACCOUNT` | no | the implementer accounts: one or more account names, split by spaces, in order | `implementer` |
| `KEY_TYPE` | no | the type of each ssh key that jig makes | `ed25519` |
| `JIG_KEX` | no | the key exchanges of each ssh connection that jig sets up, split by commas | the post-quantum hybrid key exchanges that `ssh -Q kex` lists |

The owner, the host name and the GitHub owner also go into the new project's
`terms.txt`, so lint A keeps them out of its product.

The block sets the `statusLine` command of each account's Claude Code settings
to jig's status line, `/opt/jig/current/libexec/jig-statusline`, which `jig
upgrade` installs; it adds no hook of another tool. That path is jig's own
install, not a host fact, so it has no key.

## Template names

Each `@NAME@` is replaced when the file is written. The names:

| Name | Value |
| --- | --- |
| `@PROJECT@` | the project name |
| `@OWNER@`, `@HOST@`, `@GITHUB_OWNER@` | from the host config, `<srv>/host.conf` |
| `@ORCH@`, `@SPEC@` | the orchestrator and the spec writer accounts |
| `@IMPL@` | the first implementer account |
| `@IMPL_ACCOUNTS@` | the implementer accounts, split by spaces, in order |
| `@IMPL_HOMES@` | the homes of the implementer accounts, in the same order |
| `@SRV@` | the root of `blocks/`, `in/`, `out/` and `checks/` |

jig new refuses to write a file that still holds a name after this step.

`@IMPL@` holds one account in every template, because a row of `checks.tsv`
must name one account that can run it, and `jig run-check` runs such a row in
each implementer account. The two blocks hold the lists `@IMPL_ACCOUNTS@` and
`@IMPL_HOMES@`, for the steps of each account. The `state.md` template
holds the login line of `@IMPL@`, and jig new adds the same line for each other
implementer account after it.

## The block of jig add-account

`jig add-account <project> <account>` adds a project that exists to one more
implementer account. Its block, `<srv>/blocks/<project>/add-<account>.sh`, comes
from `block-add-account.sh.in`, with the names of the blocks of jig new that it
shares, such as `@PROJECT@` and `@GITHUB_OWNER@`, and these names of its own:

| Name | Value |
| --- | --- |
| `@ACCOUNT@` | the implementer account that the project gets |
| `@ACCOUNT_HOME@` | the home of that account |
| `@BRANCH@` | `BRANCH` of the orchestrator's conf file of the project |

## The blocks of jig rekey

`jig rekey <project>` makes a new key beside each deploy key of the project in
each account, and writes the block `<srv>/blocks/<project>/rekey.sh` from
`block-rekey.sh.in`. `jig rekey --accounts` makes a new key to the role
accounts for the orchestrator, and writes `<srv>/blocks/jig.host/rekey-accounts.sh`
from `block-rekey-accounts.sh.in`. Both blocks put the new keys in use and
remove an old key only after a test of the new one passes. They share
`@OWNER@`, `@HOST@` and `@KEX_LINES@` with the blocks of jig new, and have
these names of their own:

| Name | Value |
| --- | --- |
| `@KEY_TYPE@` | the value of `KEY_TYPE` of host.conf, which each new key has |
| `@STEP@` | `lib/jig_rekey_step.py`, which the block sends to each account by ssh |
| `@KEY_ACCOUNTS@`, `@KEY_REPOS@`, `@KEY_PRINTS@` | for `rekey.sh`: the account, the repository and the fingerprint of each new deploy key, in the same order |
| `@PROJECT@`, `@GITHUB_OWNER@` | for `rekey.sh`: as in the blocks of jig new |
| `@ORCH@`, `@KEY_PRINT@`, `@ACCOUNTS@` | for `rekey-accounts.sh`: the orchestrator, the fingerprint of its new key, and each other role account of its conf files |
