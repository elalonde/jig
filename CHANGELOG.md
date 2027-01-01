# jig change log

One entry for each version of jig, newest first. Each entry says what changed,
which files or formats changed, the migration steps for a project or a host that
moves to the version, and who requested the change. `jig changelog --since
<X.Y.Z>` prints the entries after the version a project is pinned to.

## 0.10.30

What changed: jig sets up any number of implementer accounts, with the new
command `jig add-account` and a copy of the push token in each account; `jig
validate prompt` checks the prompt of each implementer account, and the
`ORCHESTRATOR.md` template runs implementer tasks at once in them; the host
key `KEY_TYPE` sets the type of each ssh key that jig makes; every ssh that
jig sets up asks for a post-quantum hybrid key exchange; and the new command
`jig rekey` replaces the deploy keys of a project, or the key of the
orchestrator to the other role accounts.

`jig new`, in both forms, sets up each implementer account of the host key
`IMPL_ACCOUNT`, in its order. Up to jig 0.10.29 it set up one implementer
account, and a project that used a second account set it up by hand. It runs
the account part in each account, and its block does the owner's part in
each: the deploy keys on GitHub, the clones, the hook path of the product
clone, the trust mark, the model policy rule, jig's status line and
`~/.tmux.conf`, with the readback lines of each account. `jig new` refuses,
with one line before any file is written, a list that names an account twice,
names the orchestrator or the spec writer account, or holds a word that is
not an account name. The `state.md` of a new project has the claude.ai login
line of each implementer account, in the same order.

The new command `jig add-account <project> <account>` adds a project that
exists to one more implementer account. The orchestrator runs it in its own
account. It runs the account part of `jig new` in the new account, writes
the block `add-<account>.sh` for the owner and prints its `jig run` line.
Once both clones of the account exist, a second run adds the account at the
end of `IMPL_ACCOUNT` and `REV_ACCOUNT` of the project's conf file in each
account, the orchestrator's last, so no tool of the orchestrator starts work
in the account before its clones exist. It refuses, before any change, a
project that is not on this host, an account that ssh cannot reach, an
account that `IMPL_ACCOUNT` of the orchestrator's conf file names already,
and the orchestrator or the spec writer account. The loop reads the role
keys again at its next activity poll, so the new account gets its idle line
with no restart of the loop.

Each implementer account of a project holds the token file of the project
and pushes its product commits with it, so a build task in any implementer
account can push. A release still runs in the first account of
`IMPL_ACCOUNT`. The block of `jig new`, in both forms, ends with a step that
copies the token file of the first implementer account into each other one,
and the block `add-<account>.sh` does the same for its account. The copy has
the mode of the first file, is owned by the account that holds it, and
replaces an older copy, so a run after a renewal brings the new token. When
the first account has no token file, or an empty one, nothing is copied and
a copy that exists stays. The token goes between the two accounts over ssh
and is never printed; a send that brings no text leaves the old copy in
place and stops the block. The step then points the pushes of the account's
product clone at its copy with `tools/push-on-token.sh`. The readback has
the line `token <account>: present` or `token <account>: missing` for each
account that gets a copy.

`jig validate prompt` checks the prompt of each implementer account of a
project. Up to jig 0.10.29 it looked only for the word `implementer` on the
first line of a prompt, so a prompt for a second implementer account, such
as `implementer2`, passed without naming the sections "Comment standard" and
"Commit message standard" in its ROLE section. It now reads `IMPL_ACCOUNT`
from the conf file of the project of the first line, in the account that
runs it, and refuses a prompt of each account that the key names, with one
line for each section that is missing. With no conf file, or no key, the one
implementer account is `implementer`, as before. `jig validate --help` now
shows the rules of both checks.

The `ORCHESTRATOR.md` template of `jig new` runs implementer tasks with no
dependency between them at the same time, one in each implementer account.
Its part "Running a batch" says that a plan assumes every implementer
account of `IMPL_ACCOUNT`, and no fixed number of them, and that two tasks
that change one file depend on each other. Its part "Unit rules" says that
two implementer units never run at once in one implementer account, in
place of "Two implementer units never run at once.". Its part "Blocks" says
that each `ssh` and `scp` line of a block that runs on this host with `jig
run`, `GIT_SSH_COMMAND` included, sets `-o KexAlgorithms=` to the list of
the host key `JIG_KEX`, and that the readback has the line `kex
<destination>: <name>` for each destination of the block.

The host key `KEY_TYPE` of `/srv/jig/host.conf` sets the type of each ssh
key that jig makes: the deploy keys of `jig new`, `jig add-account` and `jig
rekey`, and the key of `jig rekey --accounts`. Without it the type stays
`ed25519`, as up to jig 0.10.29. The values are `ed25519`; three ECDSA
values, `ecdsa-` and then the curve P-256, P-384 or P-521 written in lower
case with no hyphen; `rsa-3072`; `rsa-4096`; and the two ML-DSA hybrid
types `mldsa44-ed25519` and `mldsa87-` with the curve P-384 in the same
form. The table at the top of `lib/jig_ssh.py` lists each value with the
words that `ssh-keygen` gets for it. Each command that makes a key refuses, before any change, a
value that is not one of these and a type whose name `ssh -Q key` on the
host does not list; a command that makes a deploy key also refuses the two
ML-DSA hybrid types, because GitHub documents no such key. When `ssh-keygen`
refuses the words of a type, the command stops with its line before it
writes a Host entry.

Every ssh that jig sets up now asks for a post-quantum hybrid key exchange,
with no fall back. The host key `JIG_KEX` lists the key exchanges, split by
commas; without it the list is each of `mlkem768x25519-sha256`,
`sntrup761x25519-sha512` and the older OpenSSH name of the latter that `ssh
-Q kex` lists, in that order. The list goes, as `KexAlgorithms` with no `+`,
`-` or `^`, into each ssh Host entry of a deploy key that jig writes; into
the default of `JIG_SSH` of `jig new`, `jig add-account`, `jig rekey`, `jig
start` (and so `jig report`, `jig close` and `jig send`), `jig upgrade`,
`jig branch`, `jig status`, `jig wait`, `jig cat` and the host check of `jig
privacy`, from one function of the new module `lib/jig_ssh.py`; and into
`GIT_SSH_COMMAND`, `on()` and each `ssh` line of the blocks that jig writes.
A `JIG_SSH` that the environment sets is kept as it is. A name that `ssh -Q
kex` does not list, and a list with no name, are refused before any change;
a name that is no hybrid key exchange is taken with the line `JIG_KEX:
<name> is not a post-quantum hybrid key exchange` on stderr. A host whose
ssh lists none of the three names makes every command that reaches another
account by ssh refuse with the line `JIG_KEX: no post-quantum hybrid key
exchange on this host`. On such a host, or for a remote host of the host
list whose ssh server has none of the names, the owner adds a line
`JIG_KEX=<names>` with a classical name at the end, by a block of the owner.
The readback of each block that jig writes has one line `kex <destination>:
<name>` for each account (`<account>@localhost`) and for each GitHub alias
as each account that uses it (`<alias> as <account>`), from the line `kex:
algorithm:` of one `ssh -v` connection, or `none`.

The new command `jig rekey <project>` replaces the deploy keys of a project.
In each account that a role key of the orchestrator's conf file names, it
makes a new key of the type of `KEY_TYPE` beside each deploy key, and writes
the block `rekey.sh` for the owner. The command changes no key in use and
nothing on GitHub. It refuses, before any change, a key file with no Host
entry, a Host entry that names another key file, a key file that is missing,
a new key of a type other than `KEY_TYPE` from an earlier run, and a project
with no deploy key in any account. The block, one key at a time, adds the
new key on GitHub with the access of the old key, puts it in use under the
old name with a Host entry that sets `KexAlgorithms`, tests it with `git
ls-remote` as the account, and only after a pass removes the old key from
GitHub and the disk. A failed test puts the old key and its Host entry back
and stops the block; a next run tests the new key again. A key whose old key
is not on GitHub stops the block with `failed: the old key is not on
GitHub`, before any change for that key, because the block cannot tell
which access to give the new key. A failed read of GitHub's list of deploy
keys stops the block with exit 1 and the readback cause `GitHub's list of
deploy keys failed`, and never reads as an empty list: the old key then
stays on GitHub and in its `.old` files, no later key changes, and the next
run takes the old key off GitHub. The readback names each key by account,
repository, type and fingerprint, never by its text.

`jig rekey --accounts` does the same for the key with which the orchestrator
reaches the other role accounts, for all projects at once: the block
`rekey-accounts.sh` adds the new key to `authorized_keys` of each account,
puts it in use from an entry `Host localhost` at the top of the
orchestrator's `~/.ssh/config`, and only when every test passes removes the
lines of the orchestrator's other keys from `authorized_keys`. No other key
file is removed; the readback names each such file with the line `file
<path>: kept, its line off authorized_keys`. A failed test puts back the
orchestrator's `~/.ssh/config` from its own copy,
`~/.ssh/config.before-rekey-accounts`, made at the start of each replacement
and removed at its end, so a copy from an earlier replacement never drops
the entry `Host localhost`. This key may be of a type that GitHub does not
document.

The CI workflow of jig runs its job container with an init process, which
reaps orphans. Without it a dead child could keep a process group alive, and
a test in which `jig batch` ends a `jig wait` could hang until its time
limit and turn the run red.

Files and formats: the host keys of `/srv/jig/host.conf`: `IMPL_ACCOUNT`, a
list of account names split by spaces, in order, with the default
`implementer`; `KEY_TYPE`, with the default `ed25519`; and `JIG_KEX`, a list
split by commas, with the default the hybrid key exchanges of the host; each
has a row in the table "Host config" of `templates/new/README.md`. The conf
file that `jig new` writes holds the list in `IMPL_ACCOUNT`, and the spec
writer account and then the list in `REV_ACCOUNT`; `jig validate prompt`
also reads that `IMPL_ACCOUNT`. The template names `@IMPL_ACCOUNTS@` and
`@IMPL_HOMES@`, the implementer accounts and their homes in the same order,
in the two block templates of `jig new`; `@IMPL@` stays the first account in
every template, so each row of `checks.tsv` names it. The line `KexAlgorithms
<list>` in each ssh Host entry `github-<repo>` of a deploy key that jig
writes, and the two words `--key-type=<value>` and `--kex=<list>` that the
account part `jig new-account` takes before `<project>`. The blocks
`/srv/jig/blocks/<project>/add-<account>.sh`, from
`templates/new/block-add-account.sh.in`;
`/srv/jig/blocks/<project>/rekey.sh`, from `templates/new/block-rekey.sh.in`;
and `/srv/jig/blocks/jig.host/rekey-accounts.sh`, from
`templates/new/block-rekey-accounts.sh.in`, with their readbacks under
`/srv/jig/out/`. `jig rekey --accounts` makes the folders `jig.host` with
the group and mode of a project's folders; no supervisor watches them, so
the orchestrator reads that readback by its path. The line `KEX=` of the
blocks, one name a line, and their readback lines `kex <destination>:
<name>` and `token <account>: present` or `token <account>: missing`. The
copies `~/.config/jig/<project>.conf.before-<account>` of each conf file
that `jig add-account` changes, and `~/.ssh/config.before-rekey` of each
account, each made once and never replaced, and
`~/.ssh/config.before-rekey-accounts` in the home of the orchestrator,
which exists only while a replacement of its key runs. The key files
`~/.ssh/<name>_deploy.new` and `~/.ssh/jig_accounts.new` of a new key that
waits for its block, `.old` of an old key while the block replaces it, and
the key `~/.ssh/jig_accounts` of the orchestrator with its entry `Host
localhost` below the line `# jig: the key to the role accounts`. The token
file `~/.config/jig/<project>-token` in each account of `IMPL_ACCOUNT`, and
the push URL of the product clone of each implementer account, which the
blocks set with `/opt/jig/current/tools/push-on-token.sh`. The Open line of
the push token in the `state.md` template names the token file in each
implementer account. In `.github/workflows/ci.yml` of jig, the job's
`container` has `options: --init`. The usage texts of `jig new`, `jig
new-account`, `jig add-account`, `jig rekey`, `jig start`, `jig upgrade`,
`jig branch` and `jig validate` say what changed. New modules:
`lib/jig_ssh.py` and `lib/jig_rekey_step.py`. No ledger format changes.

Migration: a project that wants the account `implementer2` runs `jig
add-account <project> implementer2`, runs the block `add-implementer2` that
it prints, as the owner, and runs `jig add-account <project> implementer2`
again, which adds the account to the conf files. A project whose conf file
names that account already, set up by hand, needs no step for its conf
files. When that account has no token file `~/.config/jig/<project>-token`,
a block of the owner copies the file from the first account of
`IMPL_ACCOUNT` of the project, with the same mode, owned by the account, and
never prints it; then it sets the push URL of the product clone of the
account with `tools/push-on-token.sh <clone>
~/.config/jig/<project>-token`, run as the account, and its readback has the
line `token <account>: present`. A token renewal writes the new token into
the file of the first account and then into each other copy; a copy that a
renewal misses shows as a failed push in that account. The line
`IMPL_ACCOUNT=implementer implementer2` in `/srv/jig/host.conf`, written by
a block of the owner, makes `jig new` set up both accounts for each new
project. The default of `JIG_SSH` asks for the hybrid key exchange from the
upgrade, with no step. The ssh Host entries of the deploy keys of an
existing project keep their lines until they get the line `KexAlgorithms`
with `jig rekey <project>` and its block, which also replaces each key with
a new key of `KEY_TYPE`; the owner runs the block with the `jig run` line
that the command prints. Each running project puts the rules of the parts
"Running a batch", "Unit rules" and "Blocks" of the `ORCHESTRATOR.md`
template into its own `ORCHESTRATOR.md`, and removes the sentence "Two
implementer units never run at once.". No restart of the loop is needed.

## 0.10.29

What changed: eight changes to the loop and watcher of `jig orch`, to
`jig batch`, `jig hold`, `jig unhold`, `jig report` and `jig run-check`,
and a new command `jig readback`.

The watcher of `jig orch <project> events --next <ID>` now ends at the
line `report: <ID> OK` of each ID that it was given on its command line,
also when that ID is a row of a running `jig batch`, with the held lines
before it. Up to jig 0.10.28 it held that line as the report of any row,
so the orchestrator that waited for the unit slept on while the unit's
account had no work: one project lost 4.5 hours of an account that way,
another 3 hours. The OK reports of the other rows, and a ctx line `soft
line sent` or `hard line sent` of a given ID, are still held, and with
no ID on the command line nothing changes.

The waiting file `~/ws/reviews/<project>/orch/waiting` now holds a wait
only while the loop has appended no line `report:` to its event file
after the modification time of the file. A report changes what the
orchestrator waits for, so a reason written before it can be stale: up
to jig 0.10.28 such a file held back the idle line of an account for
hours after the row that it named had reported. After such a report the
stall time counts again from the report line: the idle event of the
project comes one stall time after that line, and the line `idle:
<account>: ...` when every activity poll of the last stall time came
after it. A waiting file written after the report holds a wait again.
The loop keeps the time of its last report line in memory only, so a
restarted loop has none until it appends one, and a waiting file older
than its start holds no wait, as before.

The loop of `jig orch` now reads the keys `SPEC_ACCOUNT`, `IMPL_ACCOUNT`
and `REV_ACCOUNT` of the project's conf file again at each activity
poll, and the busy state of each account, the state `unit` and the idle
line of each account use that read. Up to jig 0.10.28 it read them once
at its start, so an implementer account added to `IMPL_ACCOUNT` while
the loop ran got no idle line until the next start of the loop. An
account that a key names and for which the loop keeps no state gets an
idle period at that poll, with that poll as its last end of a unit, so
its line comes one stall time later at the earliest; this holds also for
an account that was removed from the keys and named again. An account
that no key names any more gets no line. A conf file that cannot be read
or does not parse keeps the keys of the last read that worked, and the
loop goes on. The other keys of the conf file are read as before.

`jig readback` writes the readback of a block that runs in plain bash. A
block that needs Eric's own terminal, for example for a login that reads
it, cannot run behind the pipe of `jig run`, so Eric runs it with
`bash`, and up to jig 0.10.28 it wrote no readback: the supervisor
appended no line `readback:`, and the orchestrator did not wake when the
block ended. The new command `jig readback <project> <ID>` reads its
stdin and writes it as the readback that `jig run` writes, through the
same dot name and rename, so the supervisor announces it as `readback:
<ID>`. It refuses a project or an ID that `jig run` refuses, and a stdin
that is a terminal; a failed write names the path and leaves no
readback. The part "Blocks" of the `ORCHESTRATOR.md` template of `jig
new` holds the rule and the frame of such a block: each step appends its
name and exit code to a file of the block, and a trap on `EXIT` sends
that file to `jig readback`, so a failed step, an exit by `set -e` and a
Ctrl-C each still give a readback with the exit code of the step that
ended the block. The frame turns a Ctrl-C into exit 130 and a SIGTERM
into exit 143 with `trap 'exit 130' INT` and `trap 'exit 143' TERM`, so
that a stopped block never reads `exit: 0`, and its trap on `EXIT` keeps
the code first, turns `set -e` off and ends with `exit "$code"`, so that
a failed `jig readback` neither replaces the code of the step nor leaves
the file of the block in `/tmp`. The readback never holds a secret.

A row of `jig batch` whose depends-on IDs name a row of another batch of
the project that runs now waits for that row, and starts once
`status.log` on origin shows it closed OK; it gives the line `not
started <ID>: its depends-on ID <X> is not closed OK` only when that row
is no longer a row of a running batch and is not closed OK. Up to jig
0.10.28 it gave that line at once. A waiting row keeps its account, and
the batch does not end while a row waits. While a row waits, the batch
looks at origin at least every `JIG_BATCH_LOOK` seconds; a look that only
that time brings leaves the running `jig wait` of its other rows alone.
Two batches whose rows would wait for each other each start no row of
that cycle, write the line `not started <ID>: its depends-on ID <X> of
the running batch <batch file> waits for this batch`, and go on with
their other rows, so neither waits for the other.

`jig report` decides by the commit alone: when the `git add` of the
filled report fails and the `git commit --only` after it works, the
report commit is pushed. Up to jig 0.10.28 such a report refused, put
the file back and left the commit local in the orchestrator's clone,
where the next `jig report` refused it. A failed commit still puts the
file back and refuses with the failure kind `commit`.

A hold and an unhold can have an end point: `jig unhold <project>
--until <ID>` unholds now and holds again at the report `OK` of `<ID>`;
`jig unhold <project> --until <time>` unholds now and holds again at
that time; `jig hold <project> --until <time>` holds now and unholds at
that time. Up to jig 0.10.28 a hold was only on or off, so the
orchestrator had to remember the end point and act at it by hand. Plain
`jig hold` and `jig unhold` work as before and remove the end point;
plain `jig hold` writes its hold first, also over a hold line that an
end point wrote, and removes the end point after, so a failed removal
still exits 1 with its line but leaves the project held. The loop of
`jig orch` acts at the end point, also at once at its start for an end
point that came while it did not run, and `jig batch` holds the project
at the report `OK` that a hold-at-ok end point names, before its next
start. An end point removes only the hold line that it wrote itself, so
a plain hold, such as that of the weekly credit stop, is never ended by
an end point. After a reboot, the loop writes the hold line of an
`unhold-at` end point again when its time has not come. `jig orch
<project> status` prints the line `hold:`.

`jig run-check` writes the product commit of a run into its exit file,
and can skip a run that passed at the current product commit. The
commit is HEAD of the product clone beside the `-dev` clone at the start
of the command, after the wait for a heavy slot. With `jig run-check
<project> <name> --skip-passed`, the run is skipped when the newest exit
file of the row in the account has `0` and a commit, one fetch of the
product's `origin/<BRANCH>` names that commit, and the product clone is
at it with no change. A skip takes no heavy slot, runs no command,
prints `skipped: passed at <commit>` and exits 0; when a condition does
not hold, one line on stderr says why and the row runs. `jig report`
fills `checks:` for a skip as for a run.

One test is skipped from this release on: `tests/test_jig_run_check.py`,
`test_a_heavy_row_killed_at_its_cap_frees_its_slot_for_a_waiting_row`.
It failed the clean-clone proof of the release on a host with a load of
about 15, because its second row started after the one-second cap of the
first row had already freed the heavy slot, so it never waited. The code
that it tests did not change, and the test passed in CI on the same
code; the cap killed the first row and freed the slot as it should.

Files and formats: the end point file `/srv/jig/hold/<project>.until`,
one line `<written> <kind> <value> <hold line>`, with the kind
`hold-at-ok`, `hold-at` or `unhold-at`, and `-` for no owned hold line;
its directory is made with the mode 2775 and the file has the mode 664.
The hold lines `held <now> until <time>` and `held <now> at the end
point <kind> <value>` in `/run/jig/hold/<project>`, beside `held <time>`
of plain `jig hold`. The event lines `hold: <project> held: <ID>
reported OK`, `hold: <project> held: the time <HH:MM> came`, `hold:
<project> unheld: the time <HH:MM> came` and `hold: <project> still
held: the hold file holds a hold that this end point does not own`. The
line `hold: held (<line>)` or `hold: not held` of `jig orch <project>
status`, after its line `waiting:`, with ` until <ID> reports OK, then
held`, ` until <HH:MM>, then held` or ` until <HH:MM>, then unheld` when
an end point exists.

The exit file `~/ws/reviews/<project>/<ID>-<name>.exit` holds the exit
code on its first line, as before, the product commit of the run on its
second line, as 40 hex digits or `-` when the run stands for no commit
(no product clone, a change in it, or words after `<name>`), and
`skipped` on a third line at a skip; at a skip the output file
`<ID>-<name>.txt` holds the line `skipped: passed at <commit>` and
`wall: 0s`. `jig report` also reads an exit file of one line, as jig
0.10.28 writes it. The copy `/srv/jig/checks/<project>/<name>.exit` does
not change: the exit code and the head commit of `-dev`.

The new command `jig readback <project> <ID>`, which writes
`/srv/jig/out/<project>/<ID>.txt` (`JIG_SRV` in place of `/srv/jig`).
The log lines `conf: cannot read <path>: <reason>; the role keys of
<time> stay` and `conf: read again` of the loop in
`~/ws/reviews/<project>/orch/supervisor.log`, one of each for each run
of failed reads; `<time>` is the time of the last read that worked, in
the form of `date -Iseconds`. The stdout line `waits <ID>: its
depends-on ID <X> is a row of the running batch <batch file>` of `jig
batch`, once for each waiting row, and its setting `JIG_BATCH_LOOK`, the
longest time in seconds between two looks at origin while a row waits
(60 when it is not set). The usage texts of `jig readback`, `jig run`,
`jig run-check`, `jig report`, `jig batch`, `jig hold`, `jig unhold` and
`jig orch` say what changed for each. No ledger format or config key
changes.

Migration: a full product check in the premise of a prompt runs `jig
run-check <project> <name> --skip-passed`, and a project that keeps its
own file of the last passed commit can remove that file and its rule.
Each running project puts the rule of a block that runs in plain bash,
with `jig readback`, into the part "Blocks" of its own
`ORCHESTRATOR.md`. A prompt or a script that compares the whole exit
file of a check with `0` reads its first line instead, since the file
now has two or three lines. After the upgrade to 0.10.29, the
orchestrator of each running project restarts its loop at its next batch
boundary, because the new rule of the waiting file, the new read of the
role keys and each end point of a time act only in a loop that started
with 0.10.29; until then a hold with an end point of a time never ends.

## 0.10.28

What changed: two kinds of state that jig kept implicit, spread over
several tools, are now explicit, each with one owner: which ref of the
orchestrator's `-dev` clone a fetch moves, and the life of a unit in
`impl/log/status.log`.

`jig wait` and the watcher of `jig orch <project> events --next` now
fetch origin into a ref of their own, `refs/jig-wait/<BRANCH>`, and
write no `FETCH_HEAD`, as the loop of `jig orch` already does with its
own ref. So a wait no longer moves `refs/remotes/origin/<BRANCH>` of the
orchestrator's clone, and its fetch no longer makes a command of a batch
fail. Up to jig 0.10.27 they fetched into that remote-tracking ref,
which `jig start`, `jig close` and `jig report` fetch into too. Two such
fetches at once fail when origin has a new commit, and when the command
was the one that failed, the batch stopped with exit 11, 12, 4 or 14 for
no fault of its own; the orchestrator had to start it again. What `jig
wait` prints and its exit codes do not change; after a fetch that fails
it still reads the remote-tracking ref, as before.

One reader of the status log and its words: the new module
`lib/jig_unit_log.py` holds the form of a line of `status.log`, the
status words and the reading of a unit's runs on origin, and `jig start`
and `jig close` write, commit and push their lines through it. The
tools that read these use it, with the same results. A `jig start`
whose status commit fails, for example because a hook refuses it or
another git command holds the index of the clone, now leaves
`status.log` as it was. Up to jig 0.10.27 the start line stayed in the
file, uncommitted: every `jig close` then refused with "status.log has
uncommitted changes", which stopped a running batch at its next close,
and the next `jig start` sent the old line to origin together with its
own. `jig close` already put the file back in the same case, and still
does. A status line whose `git add` failed alone, while its commit
worked, is now pushed; up to jig 0.10.27 it was taken for a failed
commit and left the commit in the clone, unpushed.

A cleanup of the code of jig's tools and of its tests, with no change
in what the tools do: the same output, exit codes and usage texts.
Copies of the same code in several tools now live in one place: loading
another jig script as a module, which eleven places did for themselves,
is one function in the new `lib/jig_load.py`; appending a line to the
orchestrator's event file and replacing a file by a rename are in the
new `lib/jig_files.py`; the check whether a process group still runs is
in `lib/jig_checks.py`; and the time settings of `jig orch` and `jig
wait`, with the git helpers that `jig tag` copied, are in
`lib/jig_units.py`. The tools hold about 110 fewer lines (about 450
removed and 340 written, much of it the comments of the shared code).
The tests share their fixtures and helpers in `tests/support.py` in
place of copies: the loading of a jig script, the fake HTTP servers,
the executable doubles, the conf files and the trees of fixture files.
Every test keeps its name and its assertions, and the suite ran the same
2055 tests before and after the cleanup. The tests hold about 200 fewer
lines (about 650 removed and 450 written).

`IMPL_ACCOUNT` of the conf file now names one or more implementer
accounts, split by spaces, so that two implementer units of one project
run at once, one in each account; a conf file without the key still has
the one implementer account `implementer`. Each implementer account has
its own lock, its own account file of a running batch, its own clones
and its own approved worktree, and at most one task runs in each
account, as before. `REV_ACCOUNT` can name each implementer account, so
that a review row runs in the account of its unit row. `jig run-check`
runs a row of any implementer account in each implementer account and
writes no copy of its exit file to `/srv/jig/checks/<project>/` for it;
a row of another account still runs only in that account and gets its
copy. `jig release prepare` treats a row of each implementer account as
its own row: it runs that row itself, or the clean-clone proof covers
it, and it reads no copy for it; `--skip-check` treats such a row the
same way. Up to jig 0.10.27 both tools compared the account of a row
with the whole value of `IMPL_ACCOUNT`, so with two accounts in the key,
`jig run-check` refused the row of the other implementer and wrote
copies that no release reads, and `prepare` looked for copies that no
run writes. No tool now compares an account with the whole value of
`IMPL_ACCOUNT` or `REV_ACCOUNT`. A line `implementer: <folder>` of the
section Directories of the kickoff record holds for each implementer
account, with `~/` read in the home of the account of the session.

One lock of the orchestrator's `-dev` clone now orders `jig start`,
`jig report`, `jig close` and the looks of `jig batch` at origin, also
between two batches of one project. Up to jig 0.10.27 a `jig report` of
one batch could find the report commit of another batch in the clone
before it was pushed, and refuse with "the -dev clone ... has 1 local
commits; push them first", which stopped its batch. `jig start`, `jig
report` and `jig close` take the lock before their first fetch in that
clone and hold it until their last push; `jig batch` takes it only for
each of its own looks at origin, and never while it runs those
commands. The end of the holder frees the lock, also at SIGKILL. A
command that finds the lock held waits; after 5 seconds it prints one
line on stderr that names itself and the holder, and after 300 seconds
it refuses as it refused a busy clone before, with a line that names the
holder and the time it waited, and changes nothing: `jig start` and `jig
close` with exit 1 and the failure kind `status`, `jig report` with exit
1 and the failure kind `clone`, and `jig batch` with its exit 14. `jig
close` passes its lock on to the `jig report` of its report fill, so the
fill does not wait for its own parent. The fetch of `jig wait` and of
the watcher into their own ref takes no lock.

Files and formats: the lock file `~/.cache/jig/<project>/clone.lock` in
the orchestrator account, which the first command that takes the lock
makes; while a command holds it, the file holds one line `<command>
<unit ID> <pid>` of the holder, `batch - <pid>` for `jig batch`, and the
holder empties it when it frees the lock. The ref
`refs/jig-wait/<BRANCH>` of the waits in the orchestrator's clone, which
only `jig wait` and the watcher read. The environment variables
`JIG_CLONE_LOCK_WAIT`, the seconds of a wait for the lock (300 when it
is not set), and `JIG_CLONE_LOCK`, which a command that holds the lock
sets to `<project> <pid>` for a jig command that it runs. The key
`IMPL_ACCOUNT` of the conf file takes a list of accounts. No other file,
path, ledger format or config key changes. The usage text of `jig batch`
names the ref of the waits, and the usage texts of `jig run-check`, `jig
release`, `jig start`, `jig report`, `jig close` and `jig batch` each
say what changed for that tool. New modules: `lib/jig_unit_log.py`,
`lib/jig_load.py`, `lib/jig_files.py` and `lib/jig_clone_lock.py`.

Migration: a project with two implementer accounts does these steps, in
this order.
1. Eric runs an owner block that names both accounts in `IMPL_ACCOUNT`,
   and in `REV_ACCOUNT` where the reviews of the project run as the
   implementer, in the conf file of each account of the project, the
   orchestrator account first: the orchestrator writes no conf file of
   another account.
2. At a batch boundary, with no unit running in either implementer
   account, the orchestrator runs `jig upgrade <project> 0.10.28`; it
   reaches each account that a role key of the orchestrator's conf file
   names, so the keys of step 1 come first, and its readback names each
   account. A project that runs a local copy of jig 0.10.27 moves to
   0.10.28 the same way.
3. The lock of the orchestrator's clone needs no step: the first
   command that takes it makes its file.
4. No restart of the loop is needed for 0.10.28. The loop reads the
   role keys of its conf file when it starts, so the idle lines of an
   implementer account that step 1 added begin at its next start.
A project with one implementer account has no step but the upgrade.

## 0.10.27

What changed: `jig ctx` and `jig wait` now have the default limits
400000 tokens (start no new step) and 430000 tokens (stop after the
last complete pushed commit) for every role: the orchestrator, the spec
writer, the implementer and a reviewer. Up to jig 0.10.26 the defaults
were 200000 and 230000. The orchestrator keeps its harness base: with
`CTX_BASE` in the conf file of the project, its limits are the base
plus 400000 and the base plus 430000, and its account needs no
`JIG_CTX_SOFT` and no `JIG_CTX_HARD` settings. The four settings
`JIG_CTX_SOFT`, `JIG_CTX_HARD`, `JIG_UNIT_CTX_SOFT` and
`JIG_UNIT_CTX_HARD` stay as overrides, with the same names and the same
meaning. Because `jig wait` now sends its lines at 400000 and 430000
tokens by default, the watcher and `jig batch` need no prefix
`JIG_UNIT_CTX_SOFT=... JIG_UNIT_CTX_HARD=...` any more. The templates
of `jig new` say 400k and 430k: the unit rules of `CLAUDE.md`, and the
text on the limits of `ORCHESTRATOR.md`, which no longer names a limit
of the units. The bullet "Batches" of the `ORCHESTRATOR.md` template
now sizes each task for a context of up to 400k tokens: the steps that
read the same files go into one task, no work is split only to stay
under the old limit of 200k, and each task gets its expected minutes
for that size.

Files and formats: no file, path, ledger format or config key changes.
The usage texts of `jig ctx` and `jig wait` give the new defaults.
Changed files: `lib/jig_context.py`, `libexec/jig-ctx`,
`libexec/jig-wait`, `templates/new/dev/CLAUDE.md`,
`templates/new/dev/impl/orch/ORCHESTRATOR.md`, and the tests
`tests/test_jig_ctx.py`, `tests/test_jig_wait.py`,
`tests/test_jig_new.py` and `tests/test_jig_orch.py`.

Migration: the orchestrator of each running project does these steps
at its upgrade to 0.10.27.
1. It copies the new template text into its own files: the bullet of
   the unit rules on `jig ctx` from the `CLAUDE.md` template into its
   `CLAUDE.md`; and from the `ORCHESTRATOR.md` template into its
   `ORCHESTRATOR.md`, the text on the limits in the part "Session
   rules" (the exit codes of `jig ctx`, the limits of the orchestrator
   and the measure of the base) and the bullet "Batches" of the part
   "The job".
2. It removes its own 400k lines: the lines on the limits in the
   project parts of its `CLAUDE.md` and `ORCHESTRATOR.md`, the lines of
   its ready prompts that only say the limit again, and the prefix
   `JIG_UNIT_CTX_SOFT=... JIG_UNIT_CTX_HARD=...` of its starts of the
   watcher and of `jig batch`.
3. Settings of the orchestrator account with `JIG_CTX_SOFT=400000` and
   `JIG_CTX_HARD=430000` can stay, because they equal the defaults. It
   removes each other value of `JIG_CTX_SOFT` and `JIG_CTX_HARD` from
   the settings of its account. A session reads the settings of the
   account at its start, so the change takes effect in its next
   session.
4. A paused project does nothing until its resume, and then does these
   steps with its upgrade.
No restart of the loop is needed: each run of `jig ctx` and of `jig
wait` reads its defaults at its start. A watcher or a `jig batch` that
started before the upgrade can keep the environment and the defaults
of its start until it exits, so the orchestrator removes the prefix at
the next start of each.

## 0.10.26

What changed: the loop now wakes the orchestrator when one worker account
of the project has had no unit for the stall time while a unit runs in
another account of the project. It appends the line `idle: <account>: ...`
once for each such idle period of the account, and the period ends when a
unit starts in that account. Up to jig 0.10.25 the idle line counted only
the whole project, so it came only when no unit ran in any account, and an
orchestrator could sleep for hours while one account had no work. The
worker accounts are the accounts that the keys `SPEC_ACCOUNT`,
`IMPL_ACCOUNT` and `REV_ACCOUNT` of the conf file of the project name. The
loop gives no such line for an account while a running `jig batch` holds
that account, because a row of that batch can still start there, and none
when the waiting file was written after the last unit of that account
ended.

The watcher, `jig orch <project> events --next`, never holds the idle line
of an account. So the report lines that it holds for a running batch come
out with that line.

`jig batch` now frees an account as soon as no row of that account can
still start or run, and its last worker in that account is closed: it
removes the account file of that account then, and not only at its exit.
A second batch can then take the account. The removal writes no line to
the event file; the idle line of the account tells the orchestrator that
the account has no work.

`events --next <ID>` now takes the ID of a batch row that has not started
yet. It waits for the start of that row, and then waits on the unit as on
any other. Up to jig 0.10.25 its `jig wait` refused such an ID with "no
lock". When the batch ends before the row starts, the command prints a
line that says so and exits 0. A late line `report: <ID> STOPPED` of an
earlier start of a row that `jig batch` starts again no longer ends a new
watcher of that row: the watcher holds it, and prints it at its next end.
The watcher also holds the ctx lines of a batch row, `ctx: <ID> ...: soft
line sent` and `ctx: <ID> ...: hard line sent`, as it holds the `OK`
reports of a row. A signal that ends the watcher while it loads the reader
of batch files now ends it with nothing printed; before, the watcher took
it for a failed load, and printed the held lines and moved its mark past
them for a session that was going away.

`jig close <project> <ID>` now fills the report of a unit when `jig
report` has not run for its current run, as for a unit that the
orchestrator started by hand with `jig start`. Up to jig 0.10.25 such a
report kept `checks: none` and `context: none` until a hand run of `jig
report`. When `jig report` fails, `jig close` refuses and leaves the
session, the lock and `status.log` as they were. `jig close --no-fill`
closes with the report as it is.

A rerun of `jig release prepare` after fix commits on top of an earlier
release commit of the same version now makes the release commit again, as
an empty commit on top of the fixes. Up to jig 0.10.25 such a rerun failed
at a commit with nothing to commit, with no line that said what to do. The
earlier release commit stays in the history, below the fixes.

The `ORCHESTRATOR.md` template of `jig new`, in its part "Running a batch",
now says: before each wait, and at each line `idle: <account>: ...`, give
each idle account work, or write in the waiting file why it stays idle. An
account that a running batch holds needs neither.

The test `test_a_batch_that_ends_before_the_row_starts_ends_the_watcher`
of `tests/test_jig_orch.py` is skipped in this release. It failed once in
the `make check` of the clean-clone proof of the release, and passed on
the same code in the other runs. Its second half stops the watcher with
SIGSTOP, and the signal can land after the watcher found the batch still
running and before it read the event file, so the end line of the batch
then ends the watcher alone. The watcher does the same when a real batch
writes its end line before it exits.

Files and formats: the event file `~/ws/reviews/<project>/orch/events.log`
has a new line, `idle: <account>: no unit since <HH:MM>; start the next
step, or write why you wait in ~/ws/reviews/<project>/orch/waiting`.
`<HH:MM>` is the last end of a unit of that account, or the start of the
loop. `events --next` has a new line, `events --next: <ID>: the batch ended
before this row started`. `jig close` has the new option `--no-fill`. At a
rerun after fix commits, `jig release prepare` prints `jig release: the
entry and the version are already in the tree; release commit <commit>
made again as an empty commit`. A running batch can now remove an account
file `/run/jig/batch/<project>-<account>` before its exit; the form of the
file does not change. Changed files: `libexec/jig-orch`,
`libexec/jig-batch`, `libexec/jig-close`, `libexec/jig-release`, the
template `templates/new/dev/impl/orch/ORCHESTRATOR.md`, and their tests.
No path, ledger format or config key changes.

Migration: after the upgrade to 0.10.26, the orchestrator of each running
project puts the new text of the part "Running a batch" of the
`ORCHESTRATOR.md` template into its own `ORCHESTRATOR.md`, and restarts
its loop, because a loop that started with an older jig gives no idle line
of an account. A batch that started with an older jig keeps its account
files until its exit.

## 0.10.25

What changed: the status line now writes `~/.claude/usage.json` also when
Claude Code gives it no 5-hour window. A weekly window with a reset time
is enough. Up to jig 0.10.24 the status line then wrote nothing, so the
weekly use in the file stayed old, and a tool that reads the file did not
see that the limit of the week was near or reached. While Claude Code
gives no 5-hour window, the file keeps the last one it had until the
reset time of that window, and then has none. It never shows a 0 in its
place, because a reader would take the 0 for a measured use. The two
lines that the status line prints do not change.

The `README.md` is new. It says what jig is for and how it works, for a
reader who has not seen jig before.

Files and formats: in `~/.claude/usage.json`, the key `five_hour` is now
optional, at the top level and in `shown_at`. A reader must accept a file
with no such key. When the key is there, its value can be the last known
use and not one that Claude Code gave just now. The keys `seven_day`,
`elapsed_fraction`, `pace` and `ts` are in each file that the status line
writes, in the same form as before. Changed files:
`libexec/jig-statusline`, `README.md`, and the test
`tests/test_jig_statusline.py`. No path, ledger format or config key
changes.

Migration: none. The status line runs from `/opt/jig/current`, so the
change holds for each account of the host from the upgrade of the host
on, `jig upgrade 0.10.25`, also for a project that still uses an older
jig.

## 0.10.24

What changed: a unit that ends its turn while a background task of its
session runs, such as a helper agent or a shell command, now counts as
busy. `jig wait` and `jig batch` then wait on. Up to jig 0.10.23 they
could take such a unit for one that stopped with no report: `jig wait`
ended with exit 9 and `jig batch` started no further unit, while the
unit worked on. The hook that runs at the end of a turn now reads the
background tasks that Claude Code names in the input of the hook, and
one task of any type with the status `running` is enough. A turn that
ended at an API error still counts as idle, also while a task runs. The
limit: a unit that stopped and left a task that never ends counts as
busy too, so `jig wait` reports it only at its timeout.

`jig release <project> prepare` covers one more form of a row of
`checks.tsv`. It does not run a row again that starts with `env` and one
or more words `NAME=value`, and then runs only `make` targets of the
clean-clone proof, such as
`env CACHE_DIR=/var/cache/x make -C ../<project> check`. It prints the
line of a covered row in its place, as for the same row without `env`.
The row still runs when `env` has an option such as `-i`, when no
`NAME=value` follows it, or when a value holds a quote, a backslash, a
backquote, a parenthesis or one of `;`, `&`, `|`, `<` and `>`. The
clean-clone proof runs without the values of the row, so a row whose
value must be tested needs a target that the proof does not run.

Files and formats: the state file of a unit,
`~/ws/reviews/<project>/<ID>-state`, can hold the line
`busy background <time>`. Each jig from 0.10.12 on reads this line as
busy. Changed files: `lib/jig_unit_state.py`, `libexec/jig-release`, and
the tests `tests/test_start.py`, `tests/test_jig_wait.py` and
`tests/test_jig_release.py`. No path, ledger format or config key
changes.

Migration: none. No project changes a file. The hook runs from
`/opt/jig/current`, so the first change holds for each project of the
host from the upgrade of the host on, `jig upgrade 0.10.24`, also for a
project that still uses an older jig. The second change holds for a
project from its own `jig upgrade <project> 0.10.24` on.

## 0.10.23

What changed: the files that jig puts into a product now have neutral
names, and their text is for a public reader, because a product can
become public and `make check` and CI need these files in its tree. The
new names are `tools/comment-lint.sh` (was `tools/lint-a.sh`),
`lib/comment_lint.py` (was `lib/lint_a.py`), `lib/record_ids.py` (was
`lib/jig_ids.py`), `lib/sibling_clones.py` (was `lib/jig_clones.py`),
`tools/comment-lint-patterns.txt` (was `tools/lint-a-patterns.txt`) and
the target `comment-lint` of the `Makefile` (was `lint-a`).
`hooks/commit-msg` keeps its name, because git runs a hook only by that
name. The checks do not change: the same patterns, in the same files,
with the same exit codes. Two things change in the output lines: they
start with `comment-lint:` in place of `lint-a:`, and they name an
`internal name` where they named a `unit ID`. The headings of the
pattern file and its line `allow process IDs in test strings` keep
their words. The `CLAUDE.md` that `jig new` writes names the new files.
`jig privacy scan` reads `tools/comment-lint-patterns.txt`, and reads
`tools/lint-a-patterns.txt` in a product that has only the old file, so
a product that did not migrate yet keeps the scan of its tests.

The release notes hold no process line any more, in every project.
`jig release <project> prepare` writes no line `Units:` and no part
`Requested by:` into the entry of `CHANGELOG.md`, and the notes of the
GitHub release are that entry. The entry file that `--entry` names has
three parts: `What changed:`, `Files and formats:` and `Migration:`.
`prepare` refuses an entry file without one of them before its first
step. When an entry file still has the part `Requested by:`, `prepare`
leaves it out of the entry, says so in one line, and goes on. A release
with `--no-ci-block` whose CI was not green ends its notes with the line
`CI did not pass on this commit.`, in place of lines that named jig, the
runs of CI, the commit and the option. Releases that exist keep their
notes. This entry is the last one of jig with the line and the part,
because jig 0.10.22 prepared this release.

jig's own test suite runs its test modules in parallel. `make test` of
jig runs the new tool `tools/run-tests`, which starts each module in a
process of its own, at most 4 at one time, and fewer when the host is
busy. It prints the output of each module in one piece, then one table
of the time of each test and one result for the suite. In a measure on
one commit, the suite took 14.5 minutes with one module at a time and
5.1 minutes with 4 workers, a saving of 9.4 minutes (65 %). On a busy
host it gets fewer workers and saves less, down to nothing.
`JIG_TEST_WORKERS=<n>` sets the number of workers. This changes no other
project.

Files and formats: renamed in jig, and in each product at its
migration: `tools/lint-a.sh` to `tools/comment-lint.sh`,
`lib/lint_a.py` to `lib/comment_lint.py`, `lib/jig_ids.py` to
`lib/record_ids.py`, `lib/jig_clones.py` to `lib/sibling_clones.py`,
`tools/lint-a-patterns.txt` to `tools/comment-lint-patterns.txt`, and
the `Makefile` target `lint-a` to `comment-lint`. New text:
`hooks/commit-msg`. In the templates of `jig new`:
`templates/new/product/Makefile`,
`templates/new/product/tools/comment-lint-patterns.txt`,
`templates/new/dev/CLAUDE.md` and `templates/new/README.md`. Changed
formats: the entry file of `jig release <project> prepare`, which has
three parts, the entry of `CHANGELOG.md` with no line `Units:` and no
part `Requested by:`, and the last line of the notes of a release with
`--no-ci-block`. Changed commands: `libexec/jig-release`,
`libexec/jig-privacy` and `libexec/jig-new`; the other commands of jig
that changed only import a module or name a file by its new name. New:
`tools/run-tests`, the variable `JIG_TEST_WORKERS` and
`tests/test_run_tests.py`; the target `test` of jig's `Makefile` runs
the new tool. No state file, ledger format or config key changes.

Migration: the host and its projects move to 0.10.23 with `jig
upgrade`, as for 0.10.22: at a batch boundary, as the orchestrator
account, `jig upgrade 0.10.23` once for the host, then `jig upgrade
<project> 0.10.23`, and the orchestrator of each other running project
runs `jig upgrade <project> 0.10.23` at a batch boundary of its own
project. No loop of `jig orch` restarts. `jig upgrade` changes no file
of a product and no file of its `-dev` repo, so each project then makes
the two changes that follow, the first at the upgrade and the second
before its next release. Until the second is done, the old names keep
working in that product. jig's own product already has the new names.

First, the orchestrator changes the common part of the `CLAUDE.md` of
the project. The new text is in the installed jig, in
`/opt/jig/0.10.23/templates/new/dev/CLAUDE.md`:

- In the section "Product repo rules", the orchestrator replaces the
  whole bullet that starts with "Lint A" with the bullet of the template
  that starts with "Lint A, the comment lint of the product".
- In the section "Tool list", it replaces the first bullet, the one on
  `make check` in the product, with the first bullet of that section of
  the template.
- It keeps the project part of the file as it is. A project that holds
  its own product rules in place of the section "Product repo rules"
  changes there only each old name to its new name.
- It names the second change, the product commit, in the prompt of the
  first implementer unit of the project after the upgrade, or makes a
  unit of its own for it. Either runs before the next release of the
  project.

Second, that implementer unit makes one product commit, which holds only
the changes of this list. It compares the files of the product with
those of the installed jig 0.10.22, under `/opt/jig/0.10.22/`, and takes
the new files from `/opt/jig/0.10.23/`. The files are the four files
`tools/lint-a.sh`, `lib/lint_a.py`, `lib/jig_ids.py` and
`lib/jig_clones.py`, the hook `hooks/commit-msg`, the pattern file
`tools/lint-a-patterns.txt` and the target `lint-a` of the `Makefile`.
A product that does not have one of them has nothing to do for it.

- One of the four files or the hook, when it is byte for byte the file
  of jig 0.10.22 at the same path (`cmp` says nothing): the unit removes
  it with `git rm` and copies the file of jig 0.10.23 to the new path,
  with its mode (`cp -p`). The hook stays at its path.
- One of the four files or the hook, when it differs, because it is an
  older copy or the project changed it: the unit renames it with `git
  mv` (the hook stays at its path), changes each old name in it to the
  new name, and writes its comments and docstrings again for a reader
  who does not know jig or its process. In its output lines, the prefix
  `lint-a:` becomes `comment-lint:` and the kind `unit ID` becomes
  `internal name`. No other code line changes, so the check of the
  project stays its own.
- The pattern file: the unit renames it with `git mv` to
  `tools/comment-lint-patterns.txt`. It replaces the notes before the
  first heading line (`[process IDs]` in the template) with the notes
  before the first heading line of
  `/opt/jig/0.10.23/templates/new/product/tools/comment-lint-patterns.txt`.
  Each line of the project stays: a line before the first heading that
  `/opt/jig/0.10.22/templates/new/product/tools/lint-a-patterns.txt`
  does not hold goes after the new notes, and each line from the first
  heading on stays as it is.
- The `Makefile`: the target `lint-a` becomes `comment-lint`, in
  `.PHONY`, in the line of `check` and in its own line, and its command
  becomes `tools/comment-lint.sh`.
- Each other line that still names an old name gets the new name, for
  example in a CI workflow or a doc. This command finds them in the
  product: `git grep -n -E 'lint-a|lint_a|jig_ids|jig_clones'`. The old
  entries of the `CHANGELOG.md` of the product stay as they are.
- In the `-dev` repo, in a commit of its own there, each line that the
  same command finds in `checks.tsv` and in `mutants/` gets the new
  name, and a trace file `trace/<old path>.json` moves to
  `trace/<new path>.json`.

The unit ends with these checks. `make check` of the product passes. The
unit writes the ledger entry of the product commit, as for each product
commit. Then it looks for words of the process in the files that it
renamed or wrote again, with this command in the product clone:

```
git grep -n -i -E \
  -e '\b(jig|prompt|unit|account|approval)\b' \
  -e '\b(implementer|orchestrator|specwriter|lint +A)\b' \
  -e '-dev clone|ws/src|block name' \
  -e 'lint-a|lint_a|jig_ids|jig_clones' \
  -- tools/comment-lint.sh lib/comment_lint.py lib/record_ids.py \
  lib/sibling_clones.py tools/comment-lint-patterns.txt \
  hooks/commit-msg
```

It must print no line, and its result goes into the report of the unit.
A name in the code such as `UNIT_ID` is no match. When the command still
finds a line that the unit must keep, or when a file cannot change with
its check kept, the unit asks in `QUESTIONS.md` and does not decide it.

A project that Eric paused gets no step while the pause holds. Its
product keeps the old names, and they keep working: its `make check`
runs its own copies, and `jig privacy scan` reads the old pattern file.
It makes both changes at its first upgrade after the pause.

From 0.10.23 on, the entry file that a project gives to `jig release
<project> prepare` has three parts, with no `Requested by:`. Who
requested a change stays in the records of the `-dev` repo.

Requested by: Eric: neutral names and text for a public reader in the
files that jig puts into a product, release notes with no process line,
and a test suite of jig that runs its modules in parallel.

Units: 0 minor, 4 patch, 5 none

## 0.10.22

What changed: `jig trace form` no longer stops on a commit that holds a
file that is not UTF-8. It now reads the output of `git show` of the
commit with each byte that is not UTF-8 replaced by the replacement
character, so a binary file, or a text file in another encoding such as
Latin-1, no longer ends the command with a decode error. The skeleton
of the ledger entry then has the row of each file of the commit, so a
unit no longer writes such a ledger entry by hand. The other reads of
git in `jig trace` stay strict.

The term check, `jig terms check`, no longer reads the contents of a
file in a translation catalog of a language other than English. Such a
catalog is a folder whose name is the usual short form of
"internationalization" (the letter i, the number 18 and the letter n),
in lower case, called the catalog folder here. A file is left out when
its path has the catalog folder, then a folder named by a language tag
other than English, then at least one more part, as in
`<catalog folder>/fr/messages.po`. The rule holds at any depth of the
path, also in a vendored library, in the product tree, in a
`<directory>` such as the unpacked archives of `prepare`, and with
`--staged`. A language tag is two or three ASCII letters in lower case,
then zero or more subtags, each a `-` or `_` and one to eight letters
or digits (`fr`, `pt-BR`, `zh_CN`, `sr-Latn`). A tag that starts with
`en` before its first subtag (`en`, `en-US`, `en_GB`) reads as English,
so the check still reads the English catalog. The check still reads the
path of each file of such a catalog, so a private term in a file name
is still found; the rule does not apply to `--message` or to commit
messages, which have no path. When the check leaves out the contents of
one or more files, it prints one line on stderr at its end with the
count of those files, and its exit code does not change. The rule is
fixed in jig and has no config key; `jig terms --help` gives the exact
form of the catalog and of the line. The reason: everyday words of
other languages match private terms, so a release of a product with
translations stopped on false matches. The risk: a private term in the
contents of such a file is not found, not before a commit, not before a
push and not at a release. The same holds for a folder right under the
catalog folder whose name has the form of a language tag, such as
`src`. The project's own text belongs in the English catalog, which the
check reads. Lint A and `jig privacy scan` do not change.

Files and formats: changed files: `lib/jig_trace.py`,
`libexec/jig-trace`, `libexec/jig-terms`, and the tests
`tests/test_jig_trace.py` and `tests/test_jig_terms.py`. New: the
stderr line of `jig terms check` with the count of the catalog files
not read. No path, state file, ledger format or config key changes.

Migration: the host and its projects move to 0.10.22 with `jig
upgrade`, as for 0.10.21: at a batch boundary, as the orchestrator
account, `jig upgrade 0.10.22` once for the host, then `jig upgrade
<project> 0.10.22`, and the orchestrator of each other running project
runs `jig upgrade <project> 0.10.22` at a batch boundary of its own
project. No loop of `jig orch` restarts. No project changes a file. A
project that keeps its own copy of a rule that leaves out translation
catalogs in its term check can drop it. A project that Eric paused gets
no step.

Requested by: another project, through the inbox of jig: `jig trace
form` that does not stop on a file that is not UTF-8, and a term check
that does not read the contents of a translation catalog of a language
other than English.

Units: 0 minor, 1 patch, 5 none

## 0.10.21

What changed: `jig release <project> prepare` takes the new option
`--no-ci-block`. With it, a result of the wait for CI that is not green
does not stop that one release. The option is only for a release that
Eric names in the console: the orchestrator records his word, with its
time, in the Decisions of `state.md` and names it in the release prompt,
and the release unit gives the option only when its prompt names that
word. No conf key and no environment variable gives it, and the rule of
a test that fails on a fault of the test never gives it. Without the
option, `prepare` works as in 0.10.20: CI that is not green on the
release commit fails the release.

What the option changes: only the result "not green" of the wait, that
is exit 1 of `ci-green --wait`: a job with a conclusion other than
`success`, a run that cannot turn green, a commit with no job, or the
end of the limit. Exit 2, an answer that could not be read, still fails
the step of CI. The wait keeps its limit and its early end, and a wait
that ends not green does not end the clean-clone proof: `prepare` waits
for the proof and goes on when it passes. Then `prepare` reads the runs
of the release commit once and prints one line for each run, `jig
release: CI run <run ID> of <commit>: <status>, conclusion
<conclusion>`, or `jig release: CI of <commit>: no run`, then `jig
release: CI not green on the release commit; the release goes on
(--no-ci-block)`. When that read fails, the step of CI fails, because
such a release must name its runs. The same lines go into the record
`~/ws/reviews/<project>/release/<X.Y.Z>-ci.txt`, which each run of
`prepare` removes before its first step. The last line of such a run
ends `with CI not green (--no-ci-block)`. With the option, an exit 1 of
the row `ci-green` does not fail the step of the rows. `prepare`
refuses a second `--no-ci-block`, and refuses it together with
`--skip-check ci-green`, because the option already covers that row,
while `--skip-check ci-green` never lets CI that is not green pass.
When the record exists, `publish` adds its lines to the end of the
notes of the GitHub release, after the line `CI of the release commit
was not green (prepare --no-ci-block):`, and `verify` does not fail on
its step of CI: it prints the line of that result and then `verify: CI
of master not green, as prepare recorded with --no-ci-block (<path>)`.
Each other step of `publish` and `verify` holds.

The state folders of the build tools: each folder that a build tool
keeps from one run to the next, and that a target of the clean-clone
proof uses, now belongs inside the build folder of `prepare`: in the
clone, or under the `TMPDIR` that `prepare` sets. The removal before
each run then gives the folder new to each run, under the lock of the
project. The reason: in a release of another project, `prepare` ended
the proof during `make package` after the step of CI failed, and
`flatpak-builder` left a folder `rofiles/rofiles-<random>` in its state
folder at a fixed path outside the build folder. The next run failed in
`make package` on that folder with `fusermount3 ... Permission denied`,
with no mount and no process left, and lost about 25 minutes.
`jig-release` does not change for this, because it cannot know a path
that a `Makefile` names, and a removal there could hit a run of another
project of the account. For `flatpak-builder`, the step is a
`--state-dir` under `$TMPDIR`, or no `--state-dir` when it runs in the
clone. A cache whose key holds the content of each input, such as the
compile cache, can stay outside the build folder. When a killed run
leaves a mount under the build folder, the next run fails with `jig
release: build folder <path> not removed`; the release unit ends the
processes of the killed run, unmounts each mount with `fusermount3 -u
<path>`, and runs `prepare` again. A new test proves that a build
folder that a killed run left, with a `rofiles` folder in its `tmp/`,
is gone before the first `make` of the next run, and that run passes.

The rows of the targets of the proof: `prepare` now covers each row of
`checks.tsv` of the implementer account whose command is `make -C
../<project>` followed only by targets that the clean-clone proof ran
in the clone (`check`, `package`, `package-check`, `source-archive`),
in any order, such as `make -C ../<project> package package-check`. Up
to 0.10.20, only `make -C ../<project> check` was covered. A covered
row does not run: `prepare` prints `jig release: the row <name>:
covered by the clean-clone proof of <commit>` and writes no exit file
for it, because the proof of the same run already ran those targets on
the release commit, and the release ships the files of the clone, not
of the product clone. The command is split at runs of spaces, with no
shell quoting; any other word, such as `VERSION=1` or another target,
makes the row run as before. A covered row makes no file in the product
clone, so a row that needs such a file must make it itself.
`--skip-check` works as before, also on a covered row. The make calls
of the proof now come from one list in `libexec/jig-release`, so the
proof and the covered rows cannot drift apart.

No CI run of a tag: `.github/workflows/ci.yml` of jig itself now runs
on `push` with `branches: ['**']`, so the push of the tag `v<X.Y.Z>` by
`publish` starts no run. Up to 0.10.20 that push started one more whole
`make check` on the release commit, about 18 minutes, and a wait for
CI after `publish` waited for it. The release commit still gets its run
on the line, which `prepare` requires green, and its run on master,
which `verify` reads. `ci-green` still reads each run of a commit. The
CI skeleton that `jig new` writes does not change.

The faster test suite: tests that covered the same code twice were
merged or cut. The starts of `jig start`
and `jig close` that do not test the watch of the start use a short
settle, the forms of a spec tag and the choice of a model are each one
test with a case for each form, two slow tests of the delivery and the
forks of `jig orch` are folded into faster ones, the stall test of the
loop ends at its stall line, four process-left tests of `jig wait` run
on the fixture clock, and the findings count of `jig batch` is one
in-process test with a case for each findings text; that count is now
its own function in `libexec/jig-batch`, with no change of behavior.
Summed by module, these tests went from 497.0 s to 396.9 s. The whole
suite, 1948 tests, passed in about 709 s on the head before this
release, against 841.6 s for the `make check` of the clean-clone proof
of 0.10.20.

Files and formats: changed files: `libexec/jig-release`,
`libexec/jig-batch`, `.github/workflows/ci.yml`, `prefs.md`,
`templates/new/dev/impl/orch/ORCHESTRATOR.md` (its part "Release
policy" names who gives `--no-ci-block`), and the tests
`tests/support.py`, `tests/test_ci_green.py`, `tests/test_jig_batch.py`,
`tests/test_jig_close.py`, `tests/test_jig_new.py`,
`tests/test_jig_orch.py`, `tests/test_jig_orch_waits.py`,
`tests/test_jig_release.py`, `tests/test_jig_wait.py`,
`tests/test_make_check.py` and `tests/test_start.py`. New: the option
`--no-ci-block` of `prepare`, its output lines, and the record
`<X.Y.Z>-ci.txt` beside the logs of `prepare`. No path, state file or
ledger format changes otherwise.

Migration: the host and its projects move to 0.10.21 with `jig
upgrade`, as for 0.10.20: at a batch boundary, as the orchestrator
account, `jig upgrade 0.10.21` once for the host, then `jig upgrade
<project> 0.10.21`, and the orchestrator of each other running project
runs `jig upgrade <project> 0.10.21` at a batch boundary of its own
project. No loop of `jig orch` restarts. A project whose targets of the
clean-clone proof keep a state folder of a build tool at a fixed path
outside the build folder moves it into the clone or under `TMPDIR`, in
a unit of its own (for `flatpak-builder`, its `--state-dir`). Other
projects change no file. A project that Eric paused gets no step.

Requested by: the releases of other projects, through the inbox of
jig: the option to release once with CI not green, with Eric's rule of
2026-12-07 ("default is fail release"); the state folders of the build
tools of the clean-clone proof; and the cover of a row of `make`
targets that the proof ran. No CI run of a tag and the faster test
suite come from jig's own reviews, after the run of the tag cost the
release of 0.10.20 about 18 minutes.

Units: 0 minor, 5 patch, 8 none

## 0.10.20

What changed: the wait for CI of each project's `jig release prepare`,
`tools/ci-green --wait`, now ends at once, as not green, when each run
of the commit is completed and a run cannot turn green: a completed run
with no job, or a completed run with the conclusion `startup_failure`.
Its last line names that run and its conclusion, and the wait no longer
goes on for its whole limit. A commit with such a run beside a green run
is no longer green, also for a single read and so for the row
`ci-green`. Up to 0.10.19, the wait ended only on a run with jobs. In a
release of another project, GitHub completed the CI run of the release
commit with `startup_failure` and no job, so the wait ran for its whole
limit of 1800 s, and the release task lost 30 minutes before it failed.

The rule of `ci-green`: a run with the status `completed` and no job,
and a run with the status `completed` and the conclusion
`startup_failure`, also with jobs, cannot turn green, because such a run
does not change. The wait ends, as before, when a job has completed with
a conclusion other than `success`. It now also ends when the commit has
at least one run, each run is completed and each job has a conclusion;
up to 0.10.19 this end also needed at least one job. The wait goes on
while the commit has no run yet, while a run is `queued` or
`in_progress` with no job listed yet, and while another run of the
commit is not completed. The limit and its line do not change. Exit 0
needs at least one job, `success` for each job, and no run that cannot
turn green. `ci-green` prints the line of each job as before, then one
line for each run that cannot turn green, `ci-green: run <run ID> cannot
turn green: conclusion <conclusion>, <n> job(s)`, with `none` when the
API gives no conclusion, and exits 1. These lines come last, so the
failure line of `prepare`, `jig release: prepare failed at CI green on
the release commit: ci-green exited 1: <last line>`, names the run and
its conclusion. `ci-green: no jobs for <commit>` is the last line only
when the commit has no job and no such run. `prepare` itself does not
change: at this failure of the wait it ends the clean-clone proof when
it still runs, removes the build folder and exits 1, as at any failure
of the wait.

Why the early end never makes a run green: it only ends a wait, and
only when each run is completed, so no job and no conclusion can still
change. The result is then read by the rule of a single read, and that
rule adds two cases of not green and removes none. So a commit that is
green for 0.10.20 is also green for 0.10.19: the proof only gets
stricter. The rule of `ci-green --line`, which the CI run of master in
jig's own product uses, does not change; it already requires at least
one job.

The tests: new tests of `ci-green` with a fixture API and a limit of the
wait longer than the time limit of the test, so that a wait that does
not end early fails the test, cover a run that could not start, a
cancelled run with no job, such a run beside a green run, a queued run
that lists no job yet, and such a run while another run goes on; two
more cover a single read. A new test of `prepare` runs it against a run
that completed with `startup_failure` and no job: it fails at the step
of CI at once, with the line of that run, and leaves no build folder.
The two tests of two stops at one time in `prepare` now end on an event:
their fixture `make` waits after SIGTERM until the test writes a file,
after the second event reached `prepare`, instead of ending 1 s after
SIGTERM, so a slow host can no longer make the test prove nothing or
fail with no fault of `prepare`. Four new tests prove the conditions of
`ci-green --line` that had none: a completed run of the line with no
job, a green run of a tag, a green run of the line that was not a push,
and the job check of `ci.yml` that runs on every push. The test of the
wall time of `jig run-check` now also requires that the time is at most
the limit of the test scale, so a time in milliseconds or a clock time
fails it, and the test of the report of a dialog in `jig orch` now also
requires a lower bound of the count of reads of the pane, so a loop that
reports at the first read fails it.

Files and formats: changed files: `tools/ci-green`,
`tests/test_ci_green.py`, `tests/test_jig_release.py`,
`tests/test_jig_run_check.py` and `tests/test_jig_orch.py`. New: the
output line `ci-green: run <run ID> cannot turn green: conclusion
<conclusion>, <n> job(s)`. No output line of `prepare`, `publish` or
`verify` changes, and no path, state file or ledger format changes.
`libexec/jig-release`, the workflow, the CI skeleton of `jig new` and
the templates do not change.

Migration: the host and its projects move to 0.10.20 with `jig upgrade`,
as for 0.10.19: at a batch boundary, as the orchestrator account, `jig
upgrade 0.10.20` once for the host, then `jig upgrade <project>
0.10.20`, and the orchestrator of each other running project runs `jig
upgrade <project> 0.10.20` at a batch boundary of its own project. No
loop of `jig orch` restarts: `jig release` runs once at each call. There
is no migration step, and no project changes a file. Each project gets
the early end with its upgrade, because `prepare` runs the `ci-green` of
the installed jig. The release of 0.10.20 itself runs with jig 0.10.19,
so its own wait for CI still ends only on a run with jobs. A project
that Eric paused gets no step.

Requested by: the release of another project, 2026-12-07, through the
inbox of jig: the wait for CI ends at once, as not green, on a run that
cannot turn green. The other changes fix faults in tests that the
review of 0.10.19 found, each of which could let a test pass on a broken
tool or fail on a slow host.

Units: 0 minor, 1 patch, 5 none

## 0.10.19

What changed: in jig's own product, the CI run of a push to master now
ends early, with success, when the same commit already has a green CI
run on its version line. `jig release prepare` no longer lets a second
stop cut short the end of the first. The tests of `jig release` keep
their scratch folders and sockets on paths that hold under a long
`TMPDIR`, so the five tests of the compile cache that 0.10.18 skipped
run again, and the tests of `jig start`, `jig run-check` and `jig orch`
hold on a loaded host. Up to 0.10.18, after `publish` moved master to
the release commit, master ran the whole suite again on that commit,
for about 14 minutes, although the run of the line had already passed
on the same commit.

The CI run of master: `.github/workflows/ci.yml` gets the permission
`actions: read` beside `contents: read`. On a push to master, after the
step that trusts the workspace, a new step runs `tools/ci-green --line`
on the commit of the run, with the token of the run. The token goes to a
file of mode 600 in the temporary folder of the runner, which the step
removes after the call, and never into the log. With `--line`,
`ci-green` reads the runs of the commit and looks for a green run of
`ci.yml` that a push started on a branch whose name is the name of a
line, digits, a dot and digits: completed, with at least one job, and
with the conclusion `success` for each job. It does not wait. Exit 0
prints `ci-green: <commit> is green on the line <line>: run <run ID>`,
with the newest such run; exit 1 prints `ci-green: no green run of
<commit> on a line`; exit 2 prints the line of the error, as before.
`--line` with `--wait` is a usage error, with exit 2. After exit 0 the
step of `make check` does not run, and the job `check` ends with
success. The early end skips a step, never the job: `ci-green` counts a
skipped job as not green, so a skipped job would make the release commit
red for each later read of its CI. After exit 1 or exit 2, or when the
step of the lookup fails in any other way, the run of master runs `make
check` as before, and that decides the run, so a lookup that breaks
costs time and never a proof. A run of the line that is still in
progress, or that failed, is no green run. On a push to a line, the
lookup does not run, and each run of a line runs `make check` as before.

Why `verify` still proves the state of master: the green run of the
line ran the same workflow file on the same commit, so on the same tree,
with the whole `make check`, and `prepare` already requires CI green on
the release commit before it stages any file. The run of master ends
with success only after that proof or after its own `make check`, so its
conclusion `success` still means that this commit passed CI. `jig
release verify` does not change: it still reads the run of `ci.yml` on
master at the release commit, and on a public repo the badge of master,
and it does not accept the run of the line in place of the run of
master. What goes is only a second run of the same suite on the same
commit on another runner. The CI skeleton that `jig new` writes does not
change, so the run of master of every other project runs as before.

Two stops at one time in `prepare`: while the clean-clone proof runs
beside the wait for CI, a second event no longer cuts short the end of
the first. When the wait for CI fails, `prepare` ignores SIGINT and
SIGTERM from that time on, as it already did after a first stop signal.
When SIGINT or SIGTERM comes first, a failure of the wait for CI after
it no longer stops the end of the commands. In both orders, `prepare`
waits up to 30 s for the process group of the running command, sends
SIGKILL to what is left, and only then removes the build folder; it
fails at the step that the first event gives and exits 1. Up to 0.10.18
the second event ended that wait at once, so the build folder could go
while a process of the step, slow to end at SIGTERM, still wrote into
its place.

The log of `prepare`: two facts of 0.10.18 now have tests, and do not
change. The last line of the log of a run is one line, `# <time> load
<loads> passed`, or `# <time> load <loads> failed at <step>` with the
name of the step as its line on the terminal gives it, on that same
line; the entry of 0.10.18 said that the word follows the line, which
read as a line of its own. A run that refuses before its first step,
because another run holds the lock or because of a wrong
`--skip-check`, writes no log and so takes no number of a log.

After a `prepare` that SIGKILL, SIGHUP or a crash ended: a command of a
step runs in a process group of its own, so it can run on after its
`prepare` with no lock, and the removal of the build folder by the next
run passes while it still runs, because Linux lets a process keep a file
or a work folder that was removed. So, before it runs `prepare` again,
the release task looks for the processes of that run, each process whose
command line or work folder is under the build folder
`jig-build-<project>/`, ends them, and names each in its report. A run
that failed at a step, with the line of that step, ended its commands
itself and needs no such search. `prepare` itself does not change for
this.

The tests: the tests of `jig release` give `prepare` a `TMPDIR` in the
test's own folder when the test sets none, so a test no longer leaves
the build folder or the lock file of `prepare` in the `TMPDIR` of the
suite, and the private tmux server of these tests has its socket in a
short folder under `/tmp`. The fixture sccache works in the folder of its
socket and binds only the name of the socket, so it listens when the
whole path is longer than the 107 bytes of a Unix socket path, as under
the long `TMPDIR` of the clean clone of a release. The five tests of the
compile cache that 0.10.18 skipped for that reason run again:
`test_the_offline_build_runs_through_a_server_of_its_own_in_its_namespace`,
`test_a_make_that_fails_only_with_the_wrapper_is_built_again_without_it`,
`test_a_make_that_fails_with_and_without_the_wrapper_fails_the_step`,
`test_a_stop_that_fails_does_not_fail_the_step_and_leaves_no_server` and
`test_sigterm_during_the_cached_build_ends_the_server_and_leaves_no_folder`.
The time scale of `tests/support.py` now also holds the tests of `jig
start`, `jig run-check` and `jig orch` on a loaded host: a test of `jig
start` that expects a refusal watches the new session up to the limit of
the scale, so that a slow fixture still draws its dialog or ends inside
the watch, and a test that expects the start to pass keeps a short
watch; the test of the wall time of `jig run-check` checks only that it
is at least 1 s; the test of the report of a dialog in `jig orch` counts
the reads of the pane by the loop, not a time; and the helper of the
tests of `jig orch` that reads the process ID of a pane reads it again,
up to the limit of the scale, when tmux answers with an empty one. The
test that the workflow holds no secret still refuses any stored secret,
and allows the token of the run once, for the lookup. The tests check
what they checked before; only their paths and times change.

Files and formats: changed files: `.github/workflows/ci.yml`,
`tools/ci-green` and `tests/test_ci_green.py`,
`tests/test_make_check.py`; `libexec/jig-release`,
`tests/test_jig_release.py` and `tests/fixtures/sccache`;
`tests/support.py`, `tests/test_start.py`, `tests/test_jig_run_check.py`
and `tests/test_jig_orch.py`. New: the option `--line` of
`tools/ci-green`, with its output lines. No output line of `prepare`,
`publish` or `verify` changes, and no path, state file or ledger format
changes. The CI skeleton of `jig new` and the templates do not change.

Migration: the host and its projects move to 0.10.19 with `jig upgrade`,
as for 0.10.18: at a batch boundary, as the orchestrator account, `jig
upgrade 0.10.19` once for the host, then `jig upgrade <project> 0.10.19`,
and the orchestrator of each other running project runs `jig upgrade
<project> 0.10.19` at a batch boundary of its own project. No loop of
`jig orch` restarts: `jig release` runs once at each call, and `jig
wait` does not change. There is no migration step, and no project
changes a file: the new workflow is in jig's own product only, and the
CI skeleton of `jig new` does not change. The release commit of 0.10.19
holds the new workflow, so the run of master of that commit is the first
that can end early. A project that Eric paused gets no step.

Requested by: Eric, 2026-12-06: yes to the report on the speed of a
release, for the early end of the CI run of master on a commit that is
already green on its line. The other changes fix faults that the review
and the release of 0.10.18 found, each of which could fail a later
release.

Units: 0 minor, 3 patch, 5 none

## 0.10.18

What changed: `jig release prepare` builds its clean-clone proof in one
fixed folder for each project, and its offline build uses the compile
cache of the account. It runs that proof while it waits for CI, does not
run the row of the product's `make check` a second time, and keeps one
log for each run, with the time and the load of the host. The tests of
jig hold on a loaded host, and the four tests of `jig wait` that 0.10.17
skipped run again. Up to 0.10.17 each run cloned into a new folder,
and sccache has the path of a crate in its key, so each crate of the
product missed the cache at each release; the offline build ran without
the cache at all, so it compiled each crate and each dependency.

The proof now builds in `jig-build-<project>/` under the scratch root:
the clone in `clone/`, the source archive unpacked into `offline/`, with
its one top folder renamed `source`, and the temporary files in `tmp/`.
Before the proof, `prepare` removes that folder whole, with anything a
run that SIGKILL or a crash ended left in it, and makes it again, empty,
with mode 700; a removal that fails fails the step with the one line
`jig release: build folder <path> not removed`. The folder still goes at
the end of the step. The folder of the terms check stays a new folder.
The line of the free space of the scratch root now comes after the
removal, so it counts the space that an old build held.

One run at a time: before its first step, and after the check of
`--skip-check`, `prepare` takes an exclusive `flock` lock on
`jig-build-<project>.lock` under the scratch root, writes its process ID
into the file, and holds the lock until it exits. While another run holds
it, `prepare` exits 1 with `jig release: another prepare of <project>
runs (pid <pid>) and uses <path>` and changes nothing. A lock file that
cannot be made or locked exits 1 with `jig release: cannot lock <path>:
<reason>`. A lock file that stays after its run holds no lock. Only the
`prepare` process holds the lock, not the commands it runs, because a
compile in the clone can start the sccache server of the account, which
would keep an inherited lock for as long as it runs. `publish` and
`verify` take no lock.

The compile cache: the builds in the clone keep the environment of
`prepare`, with `RUSTC_WRAPPER` when the account sets it, as before, and
a `make` in the clone that fails still fails the step, with no second run
without the cache. When
`RUSTC_WRAPPER` names a program with the file name `sccache`, the offline
build starts a sccache server of its own inside the namespace of
`unshare -rn`, with the environment of `prepare`, so with the cache
directory of the account, on the socket `cache.sock` in the build folder
(`SCCACHE_SERVER_UDS`), with `SCCACHE_IDLE_TIMEOUT=60` and
`SCCACHE_NO_DAEMON=1`. Without `SCCACHE_NO_DAEMON` the sccache server
leaves the process group and session of its caller; with it, the server
stays a process of the step, and SIGINT or SIGTERM ends it with the other
processes of the step. `make` runs in the same namespace with
`RUSTC_WRAPPER` and the same settings, and the server is stopped after
it. What is left in the process group of that command is then ended, so
a stop that fails does not fail the step and leaves no server. When the
socket is not there after 10 s, or the start fails, `prepare` prints `jig
release: offline build without the compile cache: <reason>` and runs
`make` without `RUSTC_WRAPPER`. When `make` fails with the cache, it
prints `jig release: offline build failed with the compile cache; again
without it`, removes `offline/`, unpacks the archive again and runs
`make` once more without `RUSTC_WRAPPER`; that run decides. So the cache
never fails the proof. With another wrapper, or none, the offline build
runs without one, as before. The offline build still runs under
`unshare -rn`, after the probe and without `LINT_TERMS`, and CI must
still be green.

The clean-clone proof during the wait for CI: after the push of the
release commit, `prepare` starts the wait for CI (`ci-green --wait`, with
the limit `JIG_RELEASE_CI_WAIT` or 1800 s from its start, as before) as a
command of its own, prints the line of the step "CI green on the release
commit", and runs the clean-clone proof at once, with the line of that
step. When the proof has passed, it waits for the end of the wait and
reads its result; the step of the release files starts only when both
passed. The first failure stops both: a wait that fails while the proof
runs ends the running command of the proof as at SIGTERM, removes the
build folder and fails the run at the step of CI; a proof that fails
while the wait runs ends the wait and fails the run at the clean-clone
proof. SIGINT or SIGTERM ends both. The output of the wait goes into the
log as one block when the wait ends, so it does not mix with the output
of the proof. Both proofs still run on the same commit and must both
pass; only their order in time changes, and a red CI run now fails the
run sooner. The wait for CI took about 15 minutes in which the host did
nothing for the release.

The row of the product's `make check`: in the step of the rows,
`prepare` no longer runs a row of the implementer account whose command
is exactly `make -C ../<project> check`. It prints in its place `jig
release: the row <name>: covered by the clean-clone proof of <commit>`,
and writes no exit file for that row. The clean-clone proof of the same
run has already passed `make check` on that commit in a new clone, which
is the stronger proof; the row ran the same suite a second time, in the
product clone, for 12 to 13 minutes. A row with another command, other
arguments or another target runs as before, and so does each other row,
`mutants` too. `--skip-check` of a covered row gives the line of a
skipped row, as for any row.

One log for each run: each run of `prepare` writes its own log,
`<X.Y.Z>-prepare-<n>.txt` in `~/ws/reviews/<project>/release/`, with
`<n>` 1 for the first run of a version and one more than the highest
`<n>` of that version for each later run. Up to 0.10.17 the log was
`<X.Y.Z>-prepare.txt`, and each run wrote over the log of the run before,
so the output of a failed run was lost. The line `jig release: version
<X.Y.Z>; output in <path>` names the log of the run. Before each step and
before each command, the log gets one line `# <time> load <loads>`,
with the time in the form of `date -Iseconds` and, as `<loads>`, the
three load averages of `/proc/loadavg`, and at the end of the run one
more such line followed by `passed` or by `failed at <step>`. When `/proc/loadavg`
cannot be read, the line says `load unknown` and the run goes on. The
lines of the steps on the terminal do not change, and no step reads the
log.

The row `mutants` of jig: `tools/run-mutants` runs the test module of a
tool with its patch under `unittest --failfast`, so that run ends at the
first test that fails or has an error. One red test is all the row needs
from that run, and in a release the runs with the patch were about half
of the time of the row. The run without the patch does not change: each
test of the module runs and must pass. A module that passes with the
patch, a patch that does not apply and a module that runs past its time
limit fail the row with their lines, as before.

The time of each test: jig's `make check` runs its suite with
`--durations=0`, which prints the time of each test, slowest first,
before the line `Ran <n> tests`, so a run shows which tests to make
shorter. The target adds no `-v`, so the tests under 0.001 s are left out
of the table, with one line that says so. The tests, the result and the
exit code do not change. A Python before 3.12 has no such option: the
suite runs as before, and `make` prints `make: this Python cannot time
each test, so the table of test times is missing`.

The time scale of the tests: each test of jig that sleeps, polls or waits
takes its times from one scale in `tests/support.py`, which holds on a
loaded host: a poll, the delay of a busy host, the limits of a wait and
of a command, and a helper that waits for an event up to a limit in place
of a fixed sleep. The four tests of `jig wait` that 0.10.17 skipped,
`test_a_process_that_ended_inside_the_quiet_time_holds_the_end_back`,
`test_a_child_that_started_with_the_session_is_no_process_left`,
`test_a_child_that_started_with_the_session_and_an_unpushed_commit_give_code_8`
and `test_a_report_only_in_the_review_directory_ends_as_stopped`, now run
`jig wait` on a fixture clock that no load moves, and their skip is
gone. The tests check what they checked before; only their times change.
`make real-start` now waits up to 60 s, not 20 s, for a hung session
before it ends it.

Five tests of the compile cache are skipped from this version on,
because the clean-clone proof of the release failed on them while the
same code had passed them in the product's `make check` and in CI:
`test_the_offline_build_runs_through_a_server_of_its_own_in_its_namespace`,
`test_a_make_that_fails_only_with_the_wrapper_is_built_again_without_it`,
`test_a_make_that_fails_with_and_without_the_wrapper_fails_the_step`,
`test_a_stop_that_fails_does_not_fail_the_step_and_leaves_no_server` and
`test_sigterm_during_the_cached_build_ends_the_server_and_leaves_no_folder`,
all in `tests/test_jig_release.py`. The fixture sccache of these tests
listens on a socket in a build folder under the temporary folder of the
test, and the clean clone runs the suite under a long `TMPDIR`, so that
path is longer than the 107 bytes of a Unix socket path. The fixture
server then cannot listen, `prepare` builds without the cache, as it
should, and the tests that expect the server fail. Under a short
`TMPDIR` they pass. The fault is in the fixture, not in `jig release`; a
later version gives the fixture a short socket path and ends the skip.

The template of `jig new`: in the part "Release policy" of
`ORCHESTRATOR.md`, the cleanup task after a release keeps the cache
directory of the compile cache of the account (`SCCACHE_DIR`, or the
default of sccache), because the next release reads it.

Files and formats: changed files: `libexec/jig-release` and its tests in
`tests/test_jig_release.py`, with a new fixture `tests/fixtures/sccache`
that records its calls and serves no compile; `tools/run-mutants` and
`tests/test_run_mutants.py`; the test target of `Makefile` and
`tests/test_make_check.py`; `templates/new/dev/impl/orch/ORCHESTRATOR.md`;
`tests/support.py`, which holds the time scale, and the test modules and
helpers that take their times from it: `tests/test_ci_green.py`,
`tests/test_hosts.py`, `tests/test_jig_batch.py`,
`tests/test_jig_branch.py`, `tests/test_jig_checks.py`,
`tests/test_jig_ctx.py`, `tests/test_jig_orch.py`,
`tests/test_jig_orch_loop.py`, `tests/test_jig_orch_waits.py`,
`tests/test_jig_run_check.py`, `tests/test_jig_send.py`,
`tests/test_jig_statusline.py`, `tests/test_jig_unit_state.py`,
`tests/test_jig_wait.py`, `tests/test_pre_commit.py`,
`tests/test_start.py`, `tests/real_start_end.py` and
`tests/test_real_start_end.py`. `tests/test_jig_release.py` marks the
five skipped tests with their reason. New paths under the scratch root of the
account: the folder `jig-build-<project>/`, there only while `prepare`
runs, and the file `jig-build-<project>.lock`, which stays. The log of
`prepare` has a new name, `<X.Y.Z>-prepare-<n>.txt` in place of
`<X.Y.Z>-prepare.txt`, a new file for each run, with the lines of the
time and the load. New output lines of `prepare`: the refusal of a
second run, the failed lock, the failed removal of the build folder, the
two lines of the build without the cache, and the line of a covered row.
The covered row of the product's `make check` has no exit file. No state
file and no ledger format changes, and no tool other than `jig release`
and `tools/run-mutants` changes.

Migration: the host and its projects move to 0.10.18 with `jig upgrade`,
as for 0.10.17: at a batch boundary, as the orchestrator account, `jig
upgrade 0.10.18` once for the host, then `jig upgrade <project> 0.10.18`,
and the orchestrator of each other running project runs `jig upgrade
<project> 0.10.18` at a batch boundary of its own project. No loop of
`jig orch` restarts: `jig release` runs once at each call, and `jig
wait` does not change. A project changes none of the files of its
product: the first `prepare` with 0.10.18 makes the build folder and the
lock file under the scratch root itself. From 0.10.18 on, a release
prompt names no row of the product's `make check` among the checks whose
exit files it reads, because `prepare` writes none for that row and its
line is the record, and a prompt or task that reads the log of `prepare`
reads `<X.Y.Z>-prepare-<n>.txt`. There are two steps for each project:

1. In the account that runs `prepare`, the first cleanup task of the
   project after the release of 0.10.18 removes each folder that an
   earlier run of `prepare` left under the scratch root of the project,
   when there are any, and names each with its size in its report. These
   are the folders whose name starts with `jig-release.`: scratch
   folders of 0.10.14 to 0.10.17 that SIGKILL or a crash left. The
   scratch root is `SCRATCH_DIR` of the conf file of the account, else
   `TMPDIR`, else `~/.cache/jig/<project>/tmp/`. No build of 0.10.18
   reads such a folder, because the build folder has another name, so
   the step only frees disk space. The task removes these folders only
   when no `prepare` runs that uses this scratch root, of this project
   or of another project of the account, so it removes no folder in
   use. The name `jig-release.` holds no project, and two projects of an
   account can have the same scratch root (`TMPDIR`, or the same value
   of `SCRATCH_DIR`). Also, from 0.10.18 the folder of the terms check is
   still a new folder with that prefix, and a project that still has
   0.10.17 makes its folder of the clean-clone proof with that prefix.
   The task keeps the file `jig-build-<project>.lock`.
2. At its upgrade to 0.10.18, the orchestrator of each project puts the
   clause of the compile cache into the part "Release policy" of its own
   `impl/orch/ORCHESTRATOR.md`: the cleanup task after a release keeps
   the cache directory of the compile cache of the account
   (`SCCACHE_DIR`, or the default of sccache), because the next release
   reads it, sccache keeps it under its own size limit, and without it
   each crate misses the cache again at each release. The template of
   `jig new` holds the clause, so a new project has it already.

A project that Eric paused gets neither step.

Requested by: Eric, 2026-12-06: "I see no risk to correctness to use
caches during prepare steps"; and Eric, 2026-12-06: yes to the report
on the speed of a release, for the row `mutants`, the time of each
test, the clean-clone proof during the wait for CI, no second run of the
product's `make check`, one log for each run of `prepare` with the time
and the load, and one time scale for the tests of jig.

Units: 0 minor, 7 patch, 10 none

## 0.10.17

What changed: the text that every task loads is shorter. Each task loads
`CLAUDE.md` and its prompt, and about 1,000 tokens of the common part of
`CLAUDE.md` were rules that only the orchestrator acts on. The common part
of the `CLAUDE.md` template of `jig new` now holds only the text that a
task needs, and that text moves into the part "Unit rules" of the common
part of the `ORCHESTRATOR.md` template, which the orchestrator loads in
each session anyway. No rule changes; only the place of the text of a rule
changes, and no tool check changes.

In the `CLAUDE.md` template: the orchestrator's row of the table of
accounts and roles is short and points to `impl/orch/ORCHESTRATOR.md`;
the sentences on the split of the roles before the table are gone; the
note on reviewers says only that a reviewer is a fresh session that writes
a findings file. The clean-room rules keep rules 2, 4 and 5 under their old
numbers, because records cite each rule by its number; rules 1 and 3 are
the orchestrator's. The three bullets on the context limits, `jig ctx` and
`OK` are two bullets that say each rule once. The paragraphs after "Comment
standard" and "Commit message standard" on the ROLE line are gone, because
`jig validate prompt` holds that rule. "Branches and tags" says that the
prompt names the line. "Checks" says how a unit runs a check, and the
vector paragraph and the section "Recompute list" now say that they are
for a project with a vector set. The tool list names only what a unit
runs.

In the `ORCHESTRATOR.md` template, part "Unit rules": the full row of the
orchestrator with the head of the table, the model of a reviewer and the
account of each review, `BRANCH` and the line of a patch, a minor and a
major, the columns of `checks.tsv` and `HEAVY_SLOTS`, the command of the
row `recompute`, the product vector directory, the phase gate without
`recompute`, the addition of the vector text before the unit that makes
the first vector set, and the commands of the orchestrator and of Eric.

In the prompt template: SESSION ECONOMY starts "the unit rules of
CLAUDE.md hold. After each step, run jig ctx and act on its exit code.
cut -c1-200; the full suite once per product commit, timed." and keeps its
lines from "Wait on CI" to its end; it no longer repeats the limits, the
action at each exit code of `jig ctx` or the `STOPPED` rule. The STEPS
line names "CLAUDE.md, Unit rules" for a refused push and for a report
that cannot be pushed, in place of their text. `jig validate prompt` still
refuses a SESSION ECONOMY section without `jig ctx`. The report template
does not change.

Four tests of `jig wait` are skipped from this version on, because the
clean-clone proof of the release failed on them on a loaded host while
the code they test had passed them before:
`test_a_process_that_ended_inside_the_quiet_time_holds_the_end_back`,
`test_a_child_that_started_with_the_session_is_no_process_left`,
`test_a_child_that_started_with_the_session_and_an_unpushed_commit_give_code_8`
and `test_a_report_only_in_the_review_directory_ends_as_stopped`, all in
`tests/test_jig_wait.py`. They poll every 0.05 s and need an unbroken
quiet time, and `jig wait` takes a gap of more than 3 polls for a freeze
of the host, so on a busy host a delay of the scheduler starts the quiet
time again. The fault is in the time scale of the tests, not in `jig
wait`; a later version fixes the tests and ends the skip.

Files and formats: changed files: `templates/new/dev/CLAUDE.md`,
`templates/new/dev/impl/orch/ORCHESTRATOR.md`, `templates/prompt.md`, and
their tests in `tests/test_jig_new.py` and `tests/test_validate.py`. No
tool, no output line and no state file changes. The ledger and the trace
are unchanged. A new test in `tests/test_jig_wait.py` checks that after a
freeze of the host, a session that `jig start` has not made yet ends the
wait with code 6 only 2 minutes of polls after the freeze. The same file
marks the four skipped tests with their reason.

Migration: a host and its projects move from 0.10.16 to 0.10.17 in this
order.

1. At a batch boundary, as the orchestrator account, run `jig upgrade
   0.10.17` once for the host, then `jig upgrade <project> 0.10.17`, and
   tell the orchestrator of each other running project, which runs `jig
   upgrade <project> 0.10.17` at a batch boundary of its own project. No
   loop of `jig orch` restarts, because no tool changes: the new text
   binds a session when it loads the files, a task at its start and the
   orchestrator at its next session.
2. The orchestrator of each running project replaces the common part of
   its `CLAUDE.md` with the common part of the `CLAUDE.md` template of
   0.10.17, with the names of its project and its accounts, and keeps its
   project part. A section of the common part that the project already
   left out stays out: the section on a known security defect of the
   reference, in a project with `reference` no. A project without a vector
   set takes out the sentence before the second paragraph of "Checks",
   that second paragraph and the section "Recompute list", also when its
   `CLAUDE.md` holds the paragraph and the section from the old template.
   In a project with a vector set, the lines that the project added to the
   section "Recompute list" stay. A section that a project holds in its
   own form keeps that form: a project with its own comment style and
   product rules keeps them in the place of the sections "Comment
   standard" and "Product repo rules".
3. It copies the moved text into the common part of its
   `ORCHESTRATOR.md`, in its part "Unit rules", where its file does not
   hold that text yet, and keeps its project part. The moved text is the
   bullets of that part of the `ORCHESTRATOR.md` template of 0.10.17 from
   "Your row of the table of accounts and roles" to "The jig commands that
   you run", with the table between them. Rules 1 and 3 of the clean room
   and the sentence on no value for `clean room` are already in the file
   and are not written there twice.
4. Each prompt that it writes after the upgrade has the form of the new
   prompt template. A prompt written before the upgrade keeps its text,
   also at a restart of its unit.
5. A project that Eric paused gets no step while the pause holds. Its
   orchestrator does the steps at its first upgrade after the end of the
   pause.

Requested by: Eric, 2026-12-05, to cut the text that every task loads.

Units: 0 minor, 2 patch, 6 none

## 0.10.16

What changed: the time caps of jig count only the time that the host ran.
When the guest that runs the accounts is stopped, its clock jumps over the
stop at the resume, so up to 0.10.15 a check that had worked for a minute
could end at once with the code of its time cap. `jig run-check` reads its
clock every 0.5 s and takes a step of more than 30 s for a stop of the
host: the step counts neither toward the cap of the row nor toward the
grace before a kill, and each stop writes one line, `jig run-check: the
host did not run for <N> s`, on stderr and into the output of the check.
jig's hooks count the cap of the term check the same way, with the line
`jig pre-commit hook: the host did not run for <N> s` (or `jig commit-msg
hook: ...`).

A stop of the host no longer counts toward the timeout of `jig wait`
either. A step of more than 3 polls between two polls is such a stop: `jig
wait` adds it to the file `<lock>.freeze` beside the lock of the unit,
prints `the host did not run for <N> s` with the new time of the timeout,
and moves the timeout later by the union of the stops in that file, so
that a wait that starts after the stop keeps the move, and a stop that two
waits saw counts once. A freeze file that does not parse moves nothing,
and each wait says so once. After a stop, the 2 minutes of the ends at
codes 6, 8, 9 and 10 count again from the first poll after it. `jig orch`
adds the same union to the time after which it takes a running unit for
dead, so that a unit that runs on after a long stop of the host is not
reported as stalled.

`jig validate prompt` checks each tag word of the ROLE section with the
code of `jig start`, and prints one line `line <N>: <text>` for each bad
word, with the refusal text of `jig start`. A prompt that `jig validate
prompt` passes is no longer refused by `jig start` for its tag. `jig
start`, which runs `jig validate prompt` first, now refuses a bad tag word
at that check, with the same text as before.

The tests of `jig new`, skipped in 0.10.15 when their fixture home was too
long, run again: they make their fixture home under `/tmp`, whatever
`TMPDIR` holds, so the line `ORCH_HOME=<home>` of their block stays short.
The tests clear `JIG_ORCH_PROJECT` from their environment, so that a test
run inside an orchestrator session behaves as any other run.
`tools/run-mutants` gives each test module 900 s, not 300 s.

Files and formats: changed files: `libexec/jig-run-check`,
`hooks/pre-commit`, `libexec/jig-wait`, `libexec/jig-orch`,
`libexec/jig-validate`, `libexec/jig-start`, `lib/jig_spec_tag.py`,
`tools/run-mutants`, `tests/support.py`, and the tests of these tools,
with `tests/test_jig_new.py` and `tests/test_jig_new_existing.py` for the
end of the skip. New file: `lib/jig_freeze.py`, which reads the freeze
file. New state file: `<lock>.freeze` beside the lock of a unit in the
review directory of the project, one line for each stop of the host that
a wait saw in the current start of the unit. New output lines: `the host
did not run for <N> s` of `jig run-check`, of jig's hooks and of `jig
wait`, and `line <N>: <text>` of `jig validate prompt` for each bad tag
word. The ledger, the trace and the files of a project are unchanged.

Migration: a host and its projects move from 0.10.15 to 0.10.16 in this
order.

1. At a batch boundary, as the orchestrator account, run `jig upgrade
   0.10.16` once for the host, then `jig upgrade <project> 0.10.16`, and
   tell the orchestrator of each other running project, which runs `jig
   upgrade <project> 0.10.16` at a batch boundary of its own project.
2. No project changes a file of its `-dev` repo or of its product for this
   version.
3. The new caps act on what starts after the upgrade: a check that a unit
   starts after the upgrade runs the new `jig run-check`, and each `jig
   start` after the upgrade installs the new hooks in the product clones
   that it uses. A watcher or a `jig batch` that starts after the upgrade
   runs the new `jig wait`; a wait that runs at the upgrade keeps the old
   code until it ends.
4. `jig orch` changed too: its check of a running unit now adds the time
   that the host did not run. A running loop keeps the code of its start,
   so each project, after its upgrade and at a batch boundary, runs `jig
   orch <project> stop` and then `jig orch <project> start`.
5. A project that keeps a rule of its own for a check that a time cap
   ended after a stop of the host can drop that rule after its upgrade,
   because the cap now counts only the time that the host ran, and the
   output of the check names each stop.

Requested by: another project, 2026-12-04, for the time caps, the timeout
of `jig wait` and the unit state of `jig orch` over a stop of the host;
another project, 2026-12-04, for the tag check of `jig validate prompt`.
The end of the skip of the `jig new` tests, the clean test environment and
the time limit of `tools/run-mutants` come from jig's own review.

Units: 0 minor, 3 patch, 7 none

## 0.10.15

What changed: jig now acts when an orchestrator session is deaf, that is, at
its input bar with no event watcher running. A new `Stop` hook of jig, with
the word `guard`, refuses once the end of an orchestrator's turn when no event
watcher runs under its Claude Code, with the line `No event watcher runs.
...`; it acts only in a session that `jig orch` started with the variable
`JIG_ORCH_PROJECT`, and passes in every other session. When a session stays
deaf, `jig orch` types one wake line into it, `jig: no event watcher runs
since ...`, after a fetch that worked, and `jig orch status` prints the
record of the watcher in the line `watcher:`. `jig orch` judges no other loop
for 3 polls after a freeze of the host, so that a host that wakes from a
pause does not report the other loops as stalled. `jig wait` ends with exit 6
only when it saw the session live at an earlier poll or when the start time
in the lock is at least 2 minutes old, so that a wait that starts before its
session gives no early end.

`jig orch events --next` holds a line `report: <ID> OK` (or `OK: <note>`) of
a row of a running `jig batch`, because `jig batch` starts the next row
itself, and prints the held lines with the next line that it does not hold,
or when the batch of a held line no longer runs. The `ORCHESTRATOR.md`
template of `jig new` says that the watcher is the only wait, what the line
of the hook and the wake line ask for, and how to treat held report lines.
`jig release verify` accepts only a CI run whose head commit is the release
commit, read with the token on a public and on a private repo, and waits up
to 20 minutes for it. `jig report` names the number of local commits of the
`-dev` clone that block its fast-forward: `the -dev clone <path> has <N>
local commits; push them first`.

The test `test_a_hold_before_a_start_again_stops_the_batch` in
`tests/test_jig_batch.py`, skipped in 0.10.14, runs again: its double of `jig
wait` now writes the hold file after the report of the unit, when its wait
has ended.

Tests of `jig new` are skipped when their fixture home is too long: 86
tests failed the `make check` of the clean-clone proof of this release on
unchanged code, the first proof made under the deeper scratch folders of
0.10.14. These tests make their home under `TMPDIR`, and `jig new` refuses a
block line of 75 characters or more, so the line `ORCH_HOME=<home>` of their
block was too long. A real home is short, so `jig new` is right. The skip is
in `skip_when_the_home_is_too_long` of `tests/test_jig_new.py`, called by
`made` there and by `made_existing` of `tests/test_jig_new_existing.py`,
which skips every test of the two files that calls one of them, and by the
two tests `test_existing_new_marks_the_orchestrators_clone_in_every_run_of_either_form`
and `test_existing_block_marks_the_dev_clone_of_the_spec_writer_and_the_implementer`
of `tests/test_jig_new_existing.py`. It acts only when `ORCH_HOME=<home>`
has 75 characters or more; with a usual `TMPDIR` every test runs. A fixture
home that does not depend on the length of `TMPDIR`, and the end of the
skip, are open.

Files and formats: changed files: `libexec/jig-orch`, `lib/jig_tmux.py`,
`lib/jig_unit_state.py`, `libexec/jig-new-account`, `libexec/jig-wait`,
`libexec/jig-release`, `libexec/jig-report`,
`templates/new/dev/impl/orch/ORCHESTRATOR.md`, the tests of these tools,
and `tests/test_jig_new.py` and `tests/test_jig_new_existing.py` for the
skipped tests.
New hook: the `Stop` hook with the word `guard` among jig's hooks, which `jig
new-account` and `jig upgrade <project> <version>` write into
`~/.claude/settings.json` of each role account. New environment variable:
`JIG_ORCH_PROJECT=<project>`, set by `jig orch` in the start command of the
orchestrator's Claude Code only. New state file: `orch/watcher` in the review
directory of the project, the loop's record of the watcher (`runs`, `none`,
or `none since <time> <n>`). New line of `jig orch status`: `watcher:`. The
ledger and the trace are unchanged.

Migration: a host and its projects move from 0.10.14 to 0.10.15 in this order.

1. At a batch boundary of jig, as the orchestrator account, run `jig upgrade
   0.10.15`, then `jig upgrade jig 0.10.15`, which writes jig's hooks, with
   the hook `guard`, into the settings of each role account of jig, and tell
   the orchestrator of each other running project, which runs `jig upgrade
   <project> 0.10.15` at a batch boundary of its own project. The settings of
   an account serve every project of the account, so the first such upgrade
   puts the hook into the orchestrator account of every project of the host.
2. In each project, after the upgrade and at a batch boundary, run `jig orch
   <project> stop` and then `jig orch <project> start`, so that the loop runs
   0.10.15, writes the hooks with the word `guard`, and starts the
   orchestrator session with the variable `JIG_ORCH_PROJECT`. Until then the
   hook passes in that session, because the variable is not set. The loops
   need this restart: the skip after a freeze, the wake line, the variable and
   the held report lines run in `jig orch`, and a running loop keeps the code
   of its start. A watcher that the session starts after the upgrade runs the
   new `events --next`.
3. A project that runs a local `Stop` guard of its own for the event watcher
   removes it: its entry in the `settings.local.json` of the clone and its
   script, so that one end of a turn gets one refusal, not two.
4. Each orchestrator puts the template text of 0.10.15 into its own
   `ORCHESTRATOR.md`, because `jig upgrade` does not change the files of a
   project's `-dev` repo: the new lines of the part "Session rules" (the
   watcher is the only wait; the line of the hook and the wake line), the
   sentence that the supervisor types only the wake line, and the held report
   lines in the parts "Durable state", "Unit rules", "The end of a turn" and
   "Running a batch".

Requested by: Eric, 2026-12-04, for the deaf session, the skip after a
freeze and the held report lines; another project, for the exit 6 of `jig
wait`, the CI run of the release commit in `jig release verify` and the
count of local commits in `jig report`.

Units: 0 minor, 2 patch, 5 none

## 0.10.14

What changed: `jig release prepare` makes its scratch folders under
`SCRATCH_DIR`, `TMPDIR` or `~/.cache/jig/<project>/tmp/`, not in the small
`/tmp`, prints the free space of that root, removes the folders also after a
failure or at SIGINT or SIGTERM, and takes `--skip-check <name>`, which skips
one row of `checks.tsv` that fails on a fault of a test, with no skip commit
and no second release commit. `jig ctx` adds the key `CTX_BASE` of the conf
file of the project to its limits, so that the limits of an orchestrator
stand above the context that the harness itself takes.

`jig tag` takes the tags of a phase whose number has one lower-case letter
after it, for a phase between two numbered phases: `spec-pNx`, `spec-pNxrM`
and `impl-pNx`, so nine forms in all; `spec-pNxrM` is a revision tag. When
two spec tags are equally near the commit to tag, the previous approved tag
is the newer one: by the phase number, then by the letter, with no letter
before `a`, then by the revision, with no revision before `r1`; the tags of
a version line come after every phase tag (up to 0.10.13: the first name in
sort order). `jig start` takes the three forms on the ROLE line, counts
`spec-pNx` and `spec-pNxrM` as approved spec tags against a kickoff tag, and
refuses with the failure kind `tag` a word on the ROLE line that starts like
a phase tag but has no tag form, such as one with a capital letter or two
letters after the phase number. Lint A takes the three forms as process IDs.

One test is skipped: `test_a_hold_before_a_start_again_stops_the_batch` in
`tests/test_jig_batch.py`, which failed the `make check` of the clean-clone
proof of this release on unchanged code. Its double of `jig wait` writes the
hold file before it commits the report and exits; on a busy host the batch
sees the hold in that gap, while the first row still runs, and its stop line
names the second row, not the first. The batch does not start the row again
in either order. The fix of the double and the end of the skip are open.

Files and formats: changed files: `libexec/jig-release`, `libexec/jig-ctx`,
`lib/jig_context.py`, `libexec/jig-tag`, `libexec/jig-start`,
`libexec/jig-start-worker`, `lib/jig_ids.py`, `prefs.md`,
`templates/new/dev/impl/orch/ORCHESTRATOR.md`,
`templates/new/product/tools/lint-a-patterns.txt`, jig's own
`tools/lint-a-patterns.txt`, the tests of these tools, and
`tests/test_jig_batch.py` for the skipped test. New keys in the
conf file of a project: `CTX_BASE`, which `jig ctx` reads in the
orchestrator account, and `SCRATCH_DIR`, which `prepare` reads in the
account that runs it; a `~` at the start of its value is the home of that
account. New lines: three process ID patterns at the end of the part
`[process IDs]` of the pattern template of lint A. The ledger and the trace
are unchanged.

Migration: a host and its projects move from 0.10.13 to 0.10.14 in this order.

1. At a batch boundary of jig, as the orchestrator account, run `jig upgrade
   0.10.14`, then `jig upgrade jig 0.10.14`, and tell the orchestrator of each
   other running project, which runs `jig upgrade <project> 0.10.14` at a
   batch boundary of its own project.
2. Once for all projects of the account, set `JIG_CTX_SOFT=150000` and
   `JIG_CTX_HARD=180000` in the settings of the orchestrator account, in
   place of the fixed sums. Until a project has its key, its base is 0 and
   its orchestrator rolls over earlier, which is safe. Then, in each project,
   measure the harness base, the first readout of `jig ctx` in a fresh
   session of the account, and write it into `CTX_BASE` of the conf file of
   the project in the orchestrator account, but only when `printenv
   JIG_CTX_SOFT` in the orchestrator's own session prints `150000`, because a
   base on top of an old fixed sum rolls the orchestrator over too late.
3. Each orchestrator puts the template text of 0.10.14 into its own
   `ORCHESTRATOR.md` and its release prompts, because `jig upgrade` does not
   change the files of a project's `-dev` repo: the option `--skip-check` in
   the part "Release policy", and the limits above the harness base with the
   way to measure it.
4. Each project adds the three new lines of the part `[process IDs]` of the
   template `templates/new/product/tools/lint-a-patterns.txt` of 0.10.14,
   `spec-p[0-9]+[a-z]`, `spec-p[0-9]+[a-z]r[0-9]+` and `impl-p[0-9]+[a-z]`, to
   the part `[process IDs]` of the pattern file of its product,
   `tools/lint-a-patterns.txt`, in a unit of the implementer, because `jig
   upgrade` does not change that file. Until then, lint A of that product
   does not refuse the new tag forms in test strings. jig's own product has
   them from 0.10.14. `jig tag` and `jig start` take the new forms with no
   step.
5. A project whose prompts set `TMPDIR` for `prepare` can drop that setting,
   because the default root is the same path. In an account that runs
   `prepare` and whose environment sets `TMPDIR` to a folder in the small
   `/tmp`, set the key `SCRATCH_DIR` in the conf file of each project there,
   for example to `~/.cache/jig/<project>/tmp`, because `TMPDIR` wins over
   the default root, and the clean build would again run in `/tmp`.
6. The loops need no restart.

Requested by: another project, for the scratch folders of `prepare` and for
the tags of a lettered phase; Eric, 2026-11-30, for `--skip-check` and the
harness base of `jig ctx`.

Units: 0 minor, 2 patch, 6 none

## 0.10.13

What changed: `jig batch` starts each ready row whose account has no running
task, keeps one account file per account under `/run/jig/batch/`, refuses a
second batch in a used account, and lets running tasks report after a stop;
`jig status` and `jig branch` read the account files. `jig wait` leaves out
the processes that started with the session before the first tool call, read
from the new `<ID>-first-tool` file that the tool hook writes, so a stopped
unit with a session-long tool server ends with exit 8 or 9.

`jig start` removes the first-tool file of an earlier start before it writes
`starting`. At a restart of the same ID, when the status log on origin holds
a start line of the ID or `~/ws/reviews/<project>/<ID>-progress.md` exists in
the worker account, it keeps the commits of the worker's `-dev` clone that
origin does not have, and rebases them onto origin when origin moved; at a
conflict it aborts the rebase, leaves the clone at its old HEAD, and refuses
with the failure kind `fast-forward` and each local commit named. At any
other start, a clone with local commits is refused with the failure kind
`fast-forward` (up to 0.10.12: `head` for a clone that was only ahead), with
each commit named. When the progress file exists, the first message of the
session is the restart line, then the prompt. The prompt template says on
its SESSION ECONOMY line: push each `-dev` commit before you stop, and on a
restart read the progress file first. `prefs.md` and the templates of `jig
new` hold Eric's rules for orchestrators: the last message to Eric restated
after a restart, with the section "Last message to Eric" of `handoff.md`; a
task named by its purpose with its ID after it; a private claude.ai link for
each mock; the answer to "big picture", with a line for the times of Eric's
messages in `state.md`; the skip of a release check on a fault of a test; the
cleanup task after each release; the batch rules of tasks at once; the act
at exit 9 of `jig wait`; a code defect as must-fix only when it is likely to
cause a failure; the new version line pushed at the head of the current line.

Files and formats: changed files: `libexec/jig-batch`, `libexec/jig-status`,
`libexec/jig-branch`, `libexec/jig-wait`, `lib/jig_unit_state.py`,
`libexec/jig-start`, `libexec/jig-start-worker`, `templates/prompt.md`,
`prefs.md`, `templates/new/dev/impl/orch/ORCHESTRATOR.md`, `handoff.md` and
`state.md` there, and the tests of these tools. New format: the account file
`/run/jig/batch/<project>-<account>`, and the first-tool file
`~/ws/reviews/<project>/<ID>-first-tool`. The ledger, the trace and the conf
file are unchanged.

Migration: a host and its projects move from 0.10.12 to 0.10.13 in this order.

1. At a batch boundary of jig, as the orchestrator account, run `jig upgrade
   0.10.13`. It installs 0.10.13 and moves `/opt/jig/current` to it, so the
   hook of `PreToolUse` writes the first-tool file in every account.
2. Then run `jig upgrade jig 0.10.13`, and tell the orchestrator of each
   other running project, which runs `jig upgrade <project> 0.10.13` at a
   batch boundary of its own project.
3. Each orchestrator puts the batch rule into the part "Running a batch" of
   its own `ORCHESTRATOR.md`: do not hold a ready implementer task for spec
   work that it does not depend on, and start it at once, in its own batch
   when needed; name each real dependency in the depends-on IDs; a second
   batch runs only in accounts that no running batch uses; act on the line
   `stopping:` as on the stop line; pass the ID of each running row to the
   watcher; `handoff.md` names each running batch with its running units.
4. Each orchestrator puts the template text of 0.10.13 into its own files,
   because `jig upgrade` does not change the files of a project's `-dev`
   repo: on the SESSION ECONOMY line of its prompts, "Push each -dev commit
   before you stop; never keep -dev commits local across a stop. On a
   restart, read the progress file first, go to the first step not done, and
   read only the files that this step and the steps after it need."; into
   its `ORCHESTRATOR.md`, the rules of `prefs.md` of 0.10.13 (the last
   message to Eric after a restart, the form of a task with its ID, the
   claude.ai link for each mock, the answer to "big picture"), the two
   release rules in its part "Release policy", and, in its part "Waiting on a
   session", the act at exit 9: read `~/ws/reviews/<project>/<ID>-report.md`
   with `jig cat` when it exists; the section "Last message to Eric" into its
   `handoff.md`, and the line of Eric's messages into its `state.md`.
5. The loops need no restart.

Requested by: Eric, 2026-11-30, for tasks at once, a restart that reads its
progress file first, and his rules for orchestrators; another project, for
the local `-dev` commits at a restart and the end of `jig wait` with no
report.

Units: 0 minor, 2 patch, 7 none

## 0.10.12

What changed: the state of a unit now comes from Claude Code hooks, and `jig
wait` compares no screens. `jig start` writes `starting <time>` to the unit's
state file, `~/ws/reviews/<project>/<ID>-state` in the worker account, and
passes its path to Claude Code as `JIG_UNIT_STATE`. The hooks of
`lib/jig_unit_state.py`, on 7 events, replace that line with `busy <tool>
<time>`, `busy model <time>`, `idle <time>` or `dialog <time>`. `jig start`
refuses with the failure kind `settings` when the worker's
`~/.claude/settings.json` lacks a hook of jig, and names each missing event
and the `jig upgrade` that writes them. `jig new-account` and `jig upgrade
<project> <version>` write the hooks and keep every other key and hook.

`jig wait` reads the state file at each poll and ends, in this order: the
report on origin (exit 0), the session end (6), an account that ssh does not
reach, or a state file that cannot be read, for 3 polls (7), a dialog by the
state file or by a missing input bar at 2 polls (3), a unit idle for 2 minutes
with no process left under Claude Code, with a commit that is not pushed (8)
or without one (9, new), a fault of the state file (10, new: hooks did not
write, no state file, or the state file does not parse), and the timeout (4).
A busy unit, also in a long check that prints nothing, does not end it. The
screen check every 10 minutes, its setting `JIG_WAIT_CHECK` and exit 5 are
gone. `JIG_WAIT_QUIET` sets the 2 minutes, for tests. The limits of a waited
unit's context come from `JIG_UNIT_CTX_SOFT` and `JIG_UNIT_CTX_HARD`, 200000
and 230000 by default; `JIG_CTX_SOFT` and `JIG_CTX_HARD` set only `jig ctx`.
`jig batch` stops at exits 8 and 9 of `jig wait` with its exit 8, and at exit
10 with its new exit 17; it no longer waits again at exit 8 or 5. The part
"Waiting on a session" of the `ORCHESTRATOR.md` template of `jig new` names
these ends and the act at each.

Files and formats: new file `lib/jig_unit_state.py`. Changed files:
`libexec/jig-start`, `libexec/jig-start-worker`, `libexec/jig-new-account`,
`libexec/jig-upgrade`, `libexec/jig-wait`, `libexec/jig-batch`,
`lib/jig_context.py`, the usage text of `libexec/jig-ctx`,
`templates/new/dev/impl/orch/ORCHESTRATOR.md`, and the tests of these tools.
New format: the state file, one line. `~/.claude/settings.json` of each role
account gains the hooks of jig. The exit codes of `jig wait` (5 gone; 9 and 10
new) and of `jig batch` (17 new; 8 also for exits 8 and 9 of `jig wait`)
change. The ledger, the trace and the conf file are unchanged.

Migration: a host and its projects move from 0.10.11 to 0.10.12 in this order.
A host still on 0.10.10 or older first takes the migrations of the versions
between. `jig start` of 0.10.12 refuses a worker account with no hooks, so each
project gets its hooks at its upgrade, before its next unit.

1. At a batch boundary of jig, as the orchestrator account, run `jig upgrade
   0.10.12`. It installs 0.10.12 under `/opt/jig/0.10.12/` and points
   `/opt/jig/current` to it.
2. Then run `jig upgrade jig 0.10.12`. It runs from 0.10.12, sets
   `JIG_VERSION` of jig and writes the hooks into each role account of jig.
   Two commands are needed because `jig upgrade` runs from `current`, and the
   `jig upgrade` of 0.10.11 writes no hooks.
3. Tell the orchestrator of each other running project. Each runs `jig
   upgrade <project> 0.10.12` at a batch boundary of its own project, since
   the command refuses while a lock of the project exists. `current` is then
   0.10.12, so one command is enough. A shared account gets the hooks once; a
   second write adds no copy.
4. Check: the first unit of each project after its upgrade starts with no
   refusal for a missing hook, and its state file holds a line other than
   `starting` within 2 minutes. The orchestrator of that project reads it with
   `jig cat <project> <account> <ID>-state`.
5. Each orchestrator drops the prefix `JIG_CTX_SOFT=200000
   JIG_CTX_HARD=230000` in front of its watcher and of `jig batch`: `jig wait`
   no longer reads these settings.
6. Each orchestrator puts the text of the part "Waiting on a session" of the
   template into its own `ORCHESTRATOR.md`, because `jig upgrade` does not
   change the files of a project's `-dev` repo: the ends of 0.10.12 and the
   escalation at each, and no screen with no change.
7. Each orchestrator runs no `jig wait` again after an end at a unit with no
   report (exit 8 or 9); it escalates.

The loops need no restart: the change is in `jig wait`, `jig start` and `jig
batch`, which the dispatcher runs from the pinned version.

Requested by: Eric, 2026-11-30, who approved this design, after about 37 wakes
a day of the orchestrators from a `jig wait` that ended on a screen with no
change at a unit that was not stuck; and the orchestrator's backlog, for the
unit limits, after units got false context lines at the orchestrator's own
limits.

Units: 0 minor, 3 patch, 11 none

## 0.10.11

What changed: `jig orch <project> stop` ends the Claude Code process below
the pane's process, when that process is a wrapper, and waits until it has
ended, so that a stopped loop leaves no Claude Code session running. A start
or a respawn of the orchestrator session whose reply from tmux comes late is
claimed once its pane runs with the loop's Claude Code ID, so that the loop
does not take it for a failed start. The usage text of `jig orch` describes
the loop of 0.10.10. The offline build of the source archive in `jig release
<project> prepare` runs without `RUSTC_WRAPPER`, so that a host with sccache
can release a Rust product. The speed test of the status line and the tests
of the wait for a heavy slot no longer fail on a loaded host.

Files and formats: changed files: `libexec/jig-orch`, with its usage text,
`libexec/jig-release`, and the tests of `jig orch`, `jig release`, `jig
run-check` and the status line. The log lines of the loop, the ledger, the
trace and the conf file are unchanged.

Migration: a host and its projects move from 0.10.10 to 0.10.11 in this order.
A host still on 0.10.9 or older first takes the migrations of the versions
between.

1. As the orchestrator account, run `jig upgrade 0.10.11`. It installs
   0.10.11 under `/opt/jig/0.10.11/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.11` as the orchestrator
   account. Check in each account that the conf file of the project reads
   `JIG_VERSION=0.10.11`.
3. Restart the loop of each project, so that it runs the new stop and claim
   code of `jig orch`.

No other step is needed.

Requested by: Eric, from faults found after 0.10.10: a stop of a loop that
left the Claude Code process below a wrapper running, a late reply of tmux
at a start, an offline build that failed on a host with sccache, and tests
that failed on a loaded host.

Units: 0 minor, 2 patch, 3 none

## 0.10.10

What changed: the loop of `jig orch` judges that its orchestrator session
has ended only from a reading of tmux, and each tmux call gets 10 seconds.
Any other failure of a tmux call, such as a timeout, is no reading: the loop
logs it once, keeps the session, and after 3 activity polls with no reading
writes `loop: no reading: <call>: <reason>`. A loop that stops itself
writes `loop: stopped: <reason>`. `jig orch <project> stop` records the stop
in the file `orch/stopped`. The loop of jig appends `loop-down: <project>
since <HH:MM:SS>: <last log line>` for each other project of the host whose
loop is down with no record of a stop. A rollover signals the Claude Code
process below the `sg` wrapper, not the wrapper. `jig batch` closes a worker
that has reported after `JIG_BATCH_CLOSE_DELAY` seconds, a whole number, 60 by
default (it was 600). The `ORCHESTRATOR.md` template of `jig new` says 1
minute for these closes, and tells the orchestrator to tell Eric at once at a
`loop-down` or `loop: stopped` line.

Files and formats: changed files: `libexec/jig-orch` and `libexec/jig-batch`,
with their usage texts, `lib/jig_tmux.py`, and
`templates/new/dev/impl/orch/ORCHESTRATOR.md`. New file: `orch/stopped` under
`~/ws/reviews/<project>/` of the orchestrator account, written by `jig orch
<project> stop`. New log lines of the loop: `loop: no reading:`, `loop:
stopped:` and `loop-down:`. `JIG_BATCH_CLOSE_DELAY` now refuses a value that
is not a whole number. The ledger, the trace and the conf file are unchanged.

Migration: a host and its projects move from 0.10.9 to 0.10.10 in this order.
A host still on 0.10.8 or older first takes the migrations of the versions
between.

1. As the orchestrator account, run `jig upgrade 0.10.10`. It installs
   0.10.10 under `/opt/jig/0.10.10/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.10` as the orchestrator
   account. Check in each account that the conf file of the project reads
   `JIG_VERSION=0.10.10`.
3. Restart the loop of each project, so that it runs the new `jig orch`.
4. For a project whose loop is down on purpose, run `jig orch <project> stop`
   once, so that it has `orch/stopped` and gets no `loop-down` line.
5. Each running orchestrator copies into its own `ORCHESTRATOR.md` the rule
   of the template: tell Eric at once at a `loop-down` or `loop: stopped`
   line, and close a reporting worker after 1 minute.
6. A caller that sets `JIG_BATCH_CLOSE_DELAY` to a fraction changes it to a
   whole number of seconds.

Requested by: Eric, after the loop of another project read a screen with no
input bar while he typed in the pane, took it for the end of its session, and
stopped, so that the project ran a day with no supervisor.

Units: 0 minor, 2 patch, 6 none

## 0.10.9

What changed: `jig privacy scan` no longer counts the co-author address of the
`Co-Authored-By` commit trailer as a match. The scan reads that address from
`CO_AUTHOR_EMAILS` in `lib/lint_a.py`, the list that lint A uses for the
trailer, and compares it as lint A does, in any letter case. Every other
address is still a match, also another address in the same domain.

Files and formats: changed file: `libexec/jig-privacy`, with its usage text.
`lib/lint_a.py`, the ledger, the trace and the conf file are unchanged.

Migration: a host and its projects move from 0.10.8 to 0.10.9 in this order. A
host still on 0.10.7 first takes the migration of 0.10.8.

1. As the orchestrator account, run `jig upgrade 0.10.9`. It installs 0.10.9
   under `/opt/jig/0.10.9/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.9` as the orchestrator
   account. Check in each account that the conf file of the project reads
   `JIG_VERSION=0.10.9`.

No other step.

Requested by: another project, so that the privacy scan of its release does not
fail on the trailer address that its commits carry, and its release is not
blocked.

Units: 0 minor, 1 patch, 1 none

## 0.10.8

What changed: a unit now watches its own context size, and a unit that stops
with steps left says so in its report.

- `jig ctx` has the default limits 200000 tokens (exit 3: start no new step)
  and 230000 tokens (exit 4: stop after the last complete pushed commit). Up
  to 0.10.7 the limits were 250000 and 280000. Exit 0 means go on, and exit 2
  means no size could be read. A unit runs `jig ctx` after each step.
- `jig start` adds the rule `Bash(jig ctx:*)` once to `permissions.allow` in
  the clone's `.claude/settings.local.json`, and keeps the other rules and
  keys, so that the unit can run `jig ctx` without a permission prompt.
- `jig validate prompt` refuses a prompt whose SESSION ECONOMY section does
  not name `jig ctx`.
- `jig wait` reads the context size of the unit it waits on, and sends the
  unit one line when it reaches the soft limit and one when it reaches the
  hard limit, once each for each start of the unit, also across several
  `jig wait` calls.
- Reports have the new status `STOPPED: <reason>` for a unit that stops with
  steps left. `OK` means that every step is done; a note after `OK:` keeps it
  `OK`. `jig validate report` and `jig report` accept `STOPPED: <reason>` and
  refuse `STOPPED` with no reason.
- `jig batch` on `STOPPED`: it blocks the rows that depend on the unit, closes
  the worker at once and starts the same row again, with the same prompt and
  ID, before the next row, at most 2 times. After the third `STOPPED` it
  writes a `not OK` line, runs the other rows and exits 13. A rerun of the
  batch file starts the row again.

Files and formats: changed files: `libexec/jig-ctx`, `libexec/jig-start-worker`,
`libexec/jig-validate`, `libexec/jig-wait`, `libexec/jig-batch`,
`lib/jig_units.py`, the templates `templates/prompt.md`, `templates/report.md`,
`templates/new/dev/CLAUDE.md` and `templates/new/dev/impl/orch/ORCHESTRATOR.md`.
New file: `lib/jig_context.py`. New format: the first line `STOPPED: <reason>`
of a report, and a mark file beside each unit's lock that records which limit
lines `jig wait` has sent. The ledger, the trace and the conf file are
unchanged.

Migration: a host and its projects move from 0.10.7 to 0.10.8 in this order. A
host still on 0.10.6 first takes the migration of 0.10.7, or takes both at once
with `jig upgrade 0.10.8` and the steps of 0.10.7 after it.

1. As the orchestrator account, run `jig upgrade 0.10.8`. It installs 0.10.8
   under `/opt/jig/0.10.8/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.8` as the orchestrator
   account. Check in each account that the conf file of the project reads
   `JIG_VERSION=0.10.8`.
3. The project's orchestrator edits the unit rules of the project's
   `CLAUDE.md` as in the template of `jig new`: the limits 200k and 230k in
   place of 250k and 280k; the rule to run `jig ctx` after each step (exit 0
   go on, 3 start no new step, 4 stop after the last complete pushed commit, 2
   go on and run it again after the next step); and the rule that `OK` means
   every step is done, while a unit that stops with steps left reports
   `STOPPED: <reason>`, never `OK: partial`.
4. The orchestrator edits the project's `impl/orch/ORCHESTRATOR.md`: the limits
   200k and 230k in place of 250k and 280k, and the rule for `STOPPED` beside
   the one for `NEEDS SPEC` in "Running a batch".
5. Before its batch runs, each prompt written before the upgrade gets `jig ctx`
   in its SESSION ECONOMY section, with `STOPPED: <reason>` where its report
   sentence says "not OK"; else `jig validate prompt` refuses it.

Requested by: another project, so that a unit sees its own context size and a
stopped unit in a batch is started again instead of taken for done.

Units: 0 minor, 2 patch, 4 none

## 0.10.7

What changed: line 1 of the status line, `jig-statusline`, starts with the
name of the pane's tmux session, then the user name. In an orchestrator pane it
reads `jig-orch · orchestrator · 0.10 · <model> (<effort>)`. Line 1 shows the
name of any tmux session, also one that jig did not name. Outside tmux, or when
the tmux call fails, prints nothing or takes longer than 2 s, line 1 starts with
the policy role and then the user name, or with the user name when no rule
gives a role. The role is never shown beside a tmux session name. Up to 0.10.6,
line 1 started with the user name, then the role. One tmux call gives the
session name for line 1 and for the context file, and every call of tmux has
the limit of 2 s. The name of the tmux window is unchanged.

Files and formats: changed file: `libexec/jig-statusline`. Changed output:
line 1 of the status line. The context file, the ledger, the trace and the conf
file are unchanged.

Migration: a host and its projects move from 0.10.6 to 0.10.7 in this order. A
host still on 0.10.5 first takes the migration of 0.10.6, or takes both at once
with `jig upgrade 0.10.7` and the steps of 0.10.6 after it.

1. As the orchestrator account, run `jig upgrade 0.10.7`. It installs 0.10.7
   under `/opt/jig/0.10.7/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.7` as the orchestrator
   account. Check in each account that the conf file of the project reads
   `JIG_VERSION=0.10.7`.
3. Nothing else changes for a host or a project.

Requested by: Eric, so that line 1 of the status line names the tmux session
of the pane first.

Units: 0 minor, 1 patch, 6 none

## 0.10.6

What changed: `jig release <project> publish` gives each release upload a time
limit that grows with the size of the file: 60 s plus 1 s for each started
128 KiB, so a file of 129404073 bytes has 1048 s. The limit holds for the
connection, the whole send and each wait for an answer. Up to 0.10.5, each
wait had 60 s, and a large file failed to upload. Every other request keeps
60 s for each wait. A failed upload prints `the upload of <name> (<S> bytes,
limit <L> s) failed: <reason>`.

A rerun of `publish` keeps what exists: a tag already on an origin, the
release, and each file already on the release with the staged size and hash,
each with a line that says so. A file in the state `starter`, an upload that
did not complete, is removed with the line `removed <name>, an upload that did
not complete (state starter)` and uploaded again; `--dry-run` prints `would
remove <name>`. A rerun never removes an uploaded file: a kept file that
differs from the staged one, or a file in any other state, stops the step
before any removal.

Each release upload sends a `User-Agent` header; GitHub refuses an upload
without one with HTTP 403.

Files and formats: changed file: `libexec/jig-release`. New output: the lines
of a rerun and the line of a failed upload. The ledger, the trace and the conf
file are unchanged.

Migration: a host and its projects move from 0.10.5 to 0.10.6 in this order. A
host still on 0.10.4 first takes the migration of 0.10.5, or takes both at once
with `jig upgrade 0.10.6` and the steps of 0.10.5 after it.

1. As the orchestrator account, run `jig upgrade 0.10.6`. It installs 0.10.6
   under `/opt/jig/0.10.6/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.6` as the orchestrator
   account. Check in each account that the conf file of the project reads
   `JIG_VERSION=0.10.6`.
3. Nothing else changes for a host or a project.

Requested by: another project, whose release file of about 129 MB failed to
upload in `publish`, and whose rerun failed at the same step.

Units: 0 minor, 2 patch, 5 none

## 0.10.5

What changed: `jig trace coverage` accepts a requirement whose proof is a
check of the phase gate, such as a row of `checks.tsv`, which no product test
can read. Up to 0.10.4, such a requirement had no control row and failed with
`no control row`.

A line that starts with `Checked by: <check>`, between the heading of a
requirement and the next heading, now takes the place of a control row for that
requirement; a requirement can have several. For each one, `coverage` prints
`<path>:<line>: <ID>: checked by the phase gate: <check>` on stdout, which is
no failure and leaves the exit code alone. A `Checked by:` line that names no
check fails with `no check named` and takes the place of no control row. A
`Checked by:` line under no requirement heading fails with the line
`<path>:<line>: Checked by: not under a requirement`.

Files and formats: changed files: `libexec/jig-trace` with its usage text, and
`lib/jig_trace.py`. New format: the `Checked by:` line in the records of a
requirement class. New output: the stdout line of each `Checked by:` line. The
ledger, the trace and the conf file are unchanged.

Migration: a host and its projects move from 0.10.4 to 0.10.5 in this order. A
host still on 0.10.3 first takes the migration of 0.10.4, or takes both at once
with `jig upgrade 0.10.5` and the steps of 0.10.4 after it.

1. As the orchestrator account, run `jig upgrade 0.10.5`. It installs 0.10.5
   under `/opt/jig/0.10.5/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.5` as the orchestrator
   account. It sets `JIG_VERSION=0.10.5` in the conf file of the project in
   each role account, and refuses while a unit holds a lock. Check in each
   account that the conf file of the project reads `JIG_VERSION=0.10.5`.
3. A project whose records have no `Checked by:` line changes nothing and sees
   no change.

Requested by: another project, whose requirement with a row of `checks.tsv` as
its proof could not pass the coverage check.

Units: 0 minor, 1 patch, 4 none

## 0.10.4

What changed: `jig release` publishes and verifies a release on a private
product repo. Up to 0.10.3, `publish` read each release file back with no
login, which fails on a private repo after the tag and the GitHub release are
made.

`publish` now reads the visibility of the product repo with the project's
token, the field `private` of `GET /repos/<owner>/<repo>`, as a check of its
own after the merge check and before the tag; `--dry-run` reads it too. It
prints `the repo <owner>/<repo> is public` or `the repo <owner>/<repo> is
private`. When the visibility cannot be read (the token file, an HTTP error,
no JSON, or a field that is not `true` or `false`), `publish` stops there with
one line that names the repo and the reason, before any action.

On a public repo the release files are read as before, with no login. On a
private repo the release is read by its tag through the API with the token,
and each file through the release asset API. A request with the token follows
no redirect; the redirect to a file is followed with no login. This holds for
the readback, for the check of the files that a rerun finds, and for `verify`.
The step `the readback with no login` is now `the readback`, and its last line
ends `with no login` or `with the token`.

`verify` steps: the visibility, the published files, the tag, and the CI state
of master: the badge of `ci.yml` on a public repo; on a private repo, the
newest completed run of `ci.yml` on master, read with the token, which must
have the conclusion `success`. The step "the repo is public" is gone, so
`verify` no longer fails on a private repo. `verify` needs the token file on a
public repo too; without it, it fails at the visibility with one line.

The template `CLAUDE.md` of `jig new`: the section "Commit message standard"
says the history of the product is written for a public reader, because a
private product can become public later.

Files and formats: changed files: `libexec/jig-release` with its help text, and
the template `CLAUDE.md` under `templates/new/dev/`. New output: the visibility
line, and the last line of the readback. The ledger, the trace and the conf
file are unchanged.

Migration: a host and its projects move from 0.10.3 to 0.10.4 in this order. A
host still on 0.10.2 first takes the migration of 0.10.3, or takes both at once
with `jig upgrade 0.10.4` and the steps of 0.10.3 after it.

1. As the orchestrator account, run `jig upgrade 0.10.4`. It installs 0.10.4
   under `/opt/jig/0.10.4/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.4` as the orchestrator
   account. It sets `JIG_VERSION=0.10.4` in the conf file of the project in
   each role account, and refuses while a unit holds a lock. Check in each
   account that the conf file of the project reads `JIG_VERSION=0.10.4`.
3. The orchestrator of each running project replaces, in the section "Commit
   message standard" of the project's own `CLAUDE.md`, the sentence "The
   history of the product is public." with "The history of the product is
   written for a public reader, because a private product can become public
   later." `jig upgrade` changes no file of a project's repo.
4. `verify` now needs the token file `~/.config/jig/<project>-token` of the
   implementer account on a public repo too, as `publish` does.
5. A project with a private product repo runs `jig release <project> publish
   --dry-run` before its first publish with 0.10.4; it must print `the repo
   <owner>/<repo> is private` and exit 0.

Requested by: another project, whose release of a private product repo failed
after the tag.

Units: 0 minor, 1 patch, 4 none

## 0.10.3

What changed: `jig orch` announces an idle orchestrator. When the project has
no running unit, the loop sends one event for each idle period,
`idle: no unit since <HH:MM>; start the next step, or write why you wait in ...`,
unless the orchestrator has written why it waits, after the last unit, in the
waiting file `~/ws/reviews/<project>/orch/waiting` (one line: `date -Iseconds`,
a space, the reason). `jig orch <project> status` prints that line as
`waiting: <line>`, or `waiting: none`. A unit that starts again ends the
period, and so do three busy polls in a row.

`jig batch` appends one line to the event file when it refuses a batch file,
`batch: <file> refused: <reason>`, and when a batch ends,
`batch: <file> ended: <exit code>`; a batch stopped by a signal ends with 128
plus the signal number.

`jig wait` exits 8 when a unit waits at its input prompt, with no running turn,
and holds a commit in one of its clones that is not pushed. `jig batch` shows
what `jig wait` printed at that end and waits for the unit again.

`jig report` no longer refuses an implementer report because of a spec
writer's vector commit pushed while the unit ran, when that commit changes only
the vector directory and its ledger entry, the start line of the spec writer's
unit and the copy of that unit's prompt are on origin. When only the prompt copy
is missing, the refusal names that unit and says to run `jig report` again after
its log commit. Each refusal ends with its reason in parentheses.

The status line: after a reset of the use that keeps its reset time, the 5 h
and weekly use now fall to the new value. `usage.json` gains the keys
`shown_at` and `sessions` beside the old ones.

The templates of `jig new`: `ORCHESTRATOR.md` gives the rule of the end of a
turn (an orchestrator that waits writes the waiting file first), the form of
the waiting file, the idle and batch event lines, and the rule of a refused
push. `CLAUDE.md` and the prompt template give the rule of a refused push: fetch,
rebase the unpushed commits and push again, up to 3 rounds while git reports no
conflict; a conflict, or a refused push in the third round, is an escalation; a
unit that cannot push its report also writes it to
`~/ws/reviews/<project>/<ID>-report.md`.

Files and formats: changed files: `libexec/jig-orch`, `libexec/jig-batch`,
`libexec/jig-wait`, `libexec/jig-report` and `libexec/jig-statusline`, with
their help texts; `templates/prompt.md`, and the templates `CLAUDE.md` and
`impl/orch/ORCHESTRATOR.md` under `templates/new/dev/`. New formats: the
waiting file, the event lines `idle:` and `batch:`, the exit code 8 of
`jig wait`, and the keys `shown_at` and `sessions` of `usage.json`. The ledger,
the trace and the conf file are unchanged.

Migration: a host and its projects move from 0.10.2 to 0.10.3 in this order. A
host still on 0.10.1 first takes the migration of 0.10.2, or takes both at once
with `jig upgrade 0.10.3` and the steps of 0.10.2 after it.

1. As the orchestrator account, run `jig upgrade 0.10.3`. It installs 0.10.3
   under `/opt/jig/0.10.3/` and points `/opt/jig/current` to it. The status
   line changes for every account at the install, with no step.
2. For each project, run `jig upgrade <project> 0.10.3` as the orchestrator
   account. It sets `JIG_VERSION=0.10.3` in the conf file of the project in
   each role account, and refuses while a unit holds a lock. Check in each
   account that the conf file of the project reads `JIG_VERSION=0.10.3`.
3. For each running project, restart its loop as the orchestrator account,
   with `jig orch <project> stop` and then `jig orch <project> start`, so that
   the loop runs the new code and the idle event is live.
4. The orchestrator of each project copies by hand into the project's own
   `impl/orch/ORCHESTRATOR.md`, from the template of 0.10.3 under
   `/opt/jig/0.10.3/templates/new/dev/impl/orch/`: the section "The end of a
   turn" with the form of the waiting file, and the handling of the idle and
   batch event lines. `jig upgrade` changes no file of a project's repo.
5. The orchestrator copies the rule of a refused push (3 rounds; a conflict or
   a third refusal escalates; the report also in
   `~/ws/reviews/<project>/<ID>-report.md`) into the project's own `CLAUDE.md`
   and `impl/orch/ORCHESTRATOR.md`, from the templates of 0.10.3 under
   `/opt/jig/0.10.3/templates/new/dev/`, in place of the older rule of one
   rebase.
6. Nothing more for the specwriter and implementer accounts.

Requested by: two other projects: one, whose orchestrator sat idle for hours
with no event; the other, whose vector commit was refused while two batches
ran. The rest: found in the code review of the line.

Units: 0 minor, 3 patch, 8 none

## 0.10.2

What changed: `jig trace check`, in its search of the tree before the import,
skips each file that git reads as binary, as `git grep -I` does, a file with
the `binary` attribute included. A binary file gives no line. 0.10.1 read
binary files too, and could report IDs that no trace entry can carry.

Files and formats: changed files: `libexec/jig-trace`, with its help text. The
ledger, the trace, the conf file and the event formats are unchanged.

Migration: a host and its projects move from 0.10.1 to 0.10.2 in this order. A
host still on 0.10.0 first takes the migration of 0.10.1, or takes both at once
with `jig upgrade 0.10.2` and the steps of 0.10.1 after it.

1. As the orchestrator account, run `jig upgrade 0.10.2`. It installs 0.10.2
   under `/opt/jig/0.10.2/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.2` as the orchestrator
   account. It sets `JIG_VERSION=0.10.2` in the conf file of the project in
   each role account, and refuses while a unit holds a lock. Check in each
   account that the conf file of the project reads `JIG_VERSION=0.10.2`.
3. Nothing more: no file of a project's repo changes, and nothing changes for
   the specwriter and implementer accounts.

Requested by: another project, because the check read binary files of its
tree.

Units: 0 minor, 1 patch, 1 none

## 0.10.1

What changed: `jig trace check` no longer asks for the ledger entry of any
release commit of the unbroken run at the head of the product: each commit
`Release <X.Y.Z>`, with the same version as the head, met by following the
first parent down from the head. A rerun of `jig release <project> prepare`
that adds a second release commit on top of the first therefore no longer needs
the ledger entry of the lower one before the rows run. A release commit below
an ordinary commit, or of another version, still needs its entry.

`jig branch`: when git refuses to switch a clone, the `kept:` reason gives all
of git's message on one line, and so names the files in the way. A failed fetch
still gives git's first line.

The prompt template: SESSION ECONOMY tells a unit to edit files with the edit
tool, never with a shell heredoc or a script that writes files. ROLE holds, for
a project with `reference` yes, the rule on a known security defect of the
reference.

The templates of `jig new`: `CLAUDE.md` has the new section "A known security
defect of the reference", and clean-room rule 1 lists `jig upgrade` and
`jig branch` beside `jig start`, `jig wait`, `jig send`, `jig close` and
`jig cat`. `ORCHESTRATOR.md` gives the watcher as
`jig orch <project> events --next [<unit ID>[:<minutes>] ...]`, started again
when its arguments change, with the minutes of a unit given in one start only,
and has the same list for rule 1.

Files and formats: changed files: `libexec/jig-trace`, `libexec/jig-branch`,
`templates/prompt.md`, and the templates `CLAUDE.md` and `ORCHESTRATOR.md`
under `templates/new/`. The ledger, the trace, the conf file and the event
formats are unchanged.

Migration: a host and its projects move from 0.10.0 to 0.10.1 in this order.

1. As the orchestrator account, run `jig upgrade 0.10.1`. It installs 0.10.1
   under `/opt/jig/0.10.1/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.1` as the orchestrator
   account. It sets `JIG_VERSION=0.10.1` in the conf file of the project in
   each role account, and refuses while a unit holds a lock. Check in each
   account that the conf file of the project reads `JIG_VERSION=0.10.1`.
3. The orchestrator of each project copies by hand into the project's own
   `CLAUDE.md`, from the template `CLAUDE.md` of 0.10.1 under
   `templates/new/`: the section "A known security defect of the reference",
   only in a project with `reference` yes; and the new list of clean-room
   rule 1, `jig start`, `jig wait`, `jig send`, `jig close`, `jig cat`,
   `jig upgrade`, `jig branch`. `jig upgrade` changes no file of a project's
   repo.
4. In the project's own `impl/orch/ORCHESTRATOR.md`, the orchestrator updates
   the watcher text to the form of the 0.10.1 template (several unit IDs, each
   with its minutes; a new start when the arguments change; the minutes in one
   start only) and the rule 1 list, where the file still holds the older form.
5. Nothing more for the specwriter and implementer accounts.

Requested by: another project, for the ledger check on a rerun of prepare; the
rest: found in the use of 0.10.0 and in the code review of the line.

Units: 0 minor, 1 patch, 7 none

## 0.10.0

What changed: a new command, `jig branch <project> <line>`, moves a project to
another version line. Run as the orchestrator account at a batch boundary, it
sets `BRANCH=<line>` in the conf file of the project in each role account,
fetches the `-dev` clone and the product clone of each account, and switches
each clean clone to the line by fast-forward only. A clone with tracked changes,
local commits, a detached HEAD, a local line that is not a fast-forward, or an
ignored file that the line would overwrite stays as it was and is named with
the reason; nothing is reset, cleaned, stashed, merged or rebased. It refuses,
and changes nothing, while a unit or a batch of the project runs, or when
origin has no such line in the product or in `-dev`. It prints one line for
each clone and each conf file, exits 1 when any of them is not on the line, and
is safe to run again. The move to a new line after a minor or major release is
now the orchestrator's, with no owner block.

`jig orch <project> events --next` takes several unit IDs, each with its
expected minutes as `<ID>:<minutes>`, and runs one `jig wait` for each. When a
wait ends other than at the unit's report, the watcher prints that wait's whole
output before its line `jig wait <ID> exit <code>: <last line>`. A mark file
that does not hold one whole number counts as no mark.

`jig trace check`: an ID in a trace entry also passes when a file of its
class's `defined` column defines it in a form that the class's coverage reads,
such as a question's heading in `QUESTIONS.md`, also when the spec documents do
not name it. The refusal of an ID that passes neither way now names both parts.

The templates of `jig new`: `ORCHESTRATOR.md` has the rule for the move after a
minor or major release. The release unit pushes the new line of the product,
the orchestrator pushes the new line of `-dev`, commits its own changes so that
its clone is clean, and runs `jig branch <project> <line>`; when it exits 1, no
batch starts on the line.

Tests: versions are compared as numbers, so 0.10.0 sorts after 0.9.2 in the
dispatcher, the install, the change log, the pre-commit hook and the release
tool; each has a test of that pair.

Files and formats: new file: `libexec/jig-branch`. Changed files:
`lib/jig_trace.py`, `libexec/jig-orch`, `libexec/jig-trace`, `README.md` and
the template `ORCHESTRATOR.md` under `templates/new/`. The arguments of
`events --next` grow from one unit ID to several, each with optional minutes;
one plain unit ID works as before. The conf file, the event file, the mark and
the trace formats are unchanged.

Migration: a host and its projects move from 0.9.2 to 0.10.0 in this order.

1. As the orchestrator account, run `jig upgrade 0.10.0`. It installs 0.10.0
   under `/opt/jig/0.10.0/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.10.0` as the orchestrator
   account. It sets `JIG_VERSION=0.10.0` in the conf file of the project in
   each role account, and refuses while a unit holds a lock. Check in each
   account that the conf file of the project reads `JIG_VERSION=0.10.0`.
3. Restart each project's orchestrator loop, so that it loads the new
   `jig orch`: let the session finish its step, then, from a shell of the
   orchestrator account outside the session, run `jig orch <project> stop` and
   then `jig orch <project> start`. The start prints a trust line for each mark
   it sets or cannot set; a line that ends in `not marked` names a folder whose
   session will wait at the dialog. A loop that is not restarted keeps the
   0.9.2 code.
4. The watcher, `jig orch <project> events --next`, may now name several unit
   IDs, each with its minutes, `<ID>:<minutes>`, when several units run.
5. After a minor or major release, the release unit pushes the new line of the
   product and the orchestrator the new line of `-dev`; then the orchestrator
   runs `jig branch <project> <line>`, with no block. Copy this rule by hand
   into the project's own `ORCHESTRATOR.md`; `jig upgrade` changes no file of a
   project's repo.
6. Nothing more for the specwriter and implementer accounts.

Requested by: other projects, for `jig branch` and for the change of
`jig trace check`; the rest: found in the use of 0.9.2 and in the code review
of the line.

Units: 1 minor, 2 patch, 2 none

## 0.9.2

What changed: `jig tag` checks a four-cell row of "Closed review loops" more
closely. The fix unit's report must have the first line `OK` or start with
`OK:`, and its `commits:` line must not be `none`. Of the documents in the
rows with the same review ID and fix ID, at least one must differ between the
oldest commit that adds the review's findings file and the commit to tag, so a
fix that changed no document of its review is refused.

`jig orch <project> events --next [<unit ID>]` is a watcher that prints the
next event and exits. It keeps a mark, `~/ws/reviews/<project>/orch/events.mark`,
so a line that comes while no watcher runs is printed by the next run, and no
line comes twice. With a unit ID it also runs `jig wait` on that unit, and
ends with one line `jig wait <unit ID> exit <code>: <last line>` when the wait
ends other than at the unit's report.

The stall check, `jig orch <project> status`, `wait-on` and the state of a
running unit all find the orchestrator account the same way: `ORCH_ACCOUNT` of
the conf file, `orchestrator` when it names none. `wait-on` reads the activity
file of the other project in that account's home, and for a mistyped project
names the missing directory first.

`make real-start`, when it is stopped, also ends its worker processes and
removes the conf file, the lock and the transcripts that it made; the approved
worktree is read-only again also when it is found at the right commit.

The templates of `jig new`: `ORCHESTRATOR.md` gives a spec document or a plan
at most one review, with one fix unit for its must-fix findings and no second
review; every other finding goes to a new file, `impl/orch/backlog.md`. The
watcher is the command `jig orch <project> events --next [<unit ID>]`, run in
the background and started again after each wake, in place of a watcher that
prints each line. At a rollover, the fresh session passes the running unit's
ID to its watcher. The prompt template asks a unit to wait on CI with a command
that ends when CI ends, to run tmux in tests on a server of its own
(`tmux -L <name>`), and, in a review prompt, to use `git --no-optional-locks
status` in a reference checkout, because a plain `git status` rewrites its
index.

Tests: the tests of the looks for forks at the end of a loop hold the looking
process while they start a late fork, and skip with the reason when a busy
host cannot hold it in time in any of 3 tries. The tests of the next-event
watcher wait for its files with a bound instead of reading them a fixed time
after its start. A watcher test ends its watcher in its cleanup. A slow CI
runner no longer turns these tests red.

Files and formats: changed files: `lib/jig_trust.py`, `libexec/jig-orch`,
`libexec/jig-tag`, the template `ORCHESTRATOR.md` under `templates/new/`,
`templates/prompt.md`, `tests/real_start.py` and `tests/real_start_end.py`.
New file of a project: `~/ws/reviews/<project>/orch/events.mark`, written by
the watcher. The table "Closed review loops" keeps its form; only the checks
of a four-cell row are stricter. The other formats are unchanged.

Migration: a host and its projects move from 0.9.1 to 0.9.2 in this order.

1. As the orchestrator account, run `jig upgrade 0.9.2`. It installs 0.9.2
   under `/opt/jig/0.9.2/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.9.2` as the orchestrator
   account. It sets `JIG_VERSION=0.9.2` in the conf file of the project in each
   role account, and refuses while a unit holds a lock. Check in each account
   that the conf file of the project reads `JIG_VERSION=0.9.2`.
3. Restart each project's orchestrator loop, so that it loads the new
   `jig orch`: let the session finish its step, then, from a shell of the
   orchestrator account outside the session, run `jig orch <project> stop` and
   then `jig orch <project> start`. The start prints a trust line for each mark
   it sets or cannot set; a line that ends in `not marked` names a folder whose
   session will wait at the dialog. A loop that is not restarted keeps the
   0.9.1 code.
4. In the orchestrator session, stop the Monitor watcher. From then on the
   watcher is the background command
   `jig orch <project> events --next [<unit ID>]`, with the running unit's ID
   while a unit runs; start it again after each wake, and never run two at
   once.
5. Copy the changed rules of the templates by hand into the project's own
   `ORCHESTRATOR.md`: one review of a spec or plan, with one fix unit and the
   backlog `impl/orch/backlog.md`; the watcher; the rollover rule for a running
   unit. `jig upgrade` changes no file of a project's repo.
6. Nothing more for the specwriter and implementer accounts.

Requested by: another project, for the line of the prompt template on
`git status` in a reference checkout; the rest: found in the use of 0.9.1 and
in the code review of the line.

Units: 0 minor, 4 patch, 8 none

## 0.9.1

What changed: `jig report`, for a product that has no branch of the conf's
`BRANCH` yet, now reads every origin branch of the product also for the vector
checks: a listed commit counts when any origin branch holds it, and the check
for vectors that no commit names reads every origin branch. In 0.9.0 only the
check of the unit's commits did so.

`jig start` and the supervisor loop, `jig orch`, set all the trust marks of a
start with one read and one rename of Claude Code's state file of the account,
instead of one write per folder. Claude Code writes that file without a lock, so
a session's write between the read and the rename was lost; jig now reads the
file's status again just before the rename, and when the file changed it reads
and changes it once more. A folder that the list holds twice, also once with `~`
and once written in full, gets its mark and one trust line; in 0.9.0 it got no
mark, and its session waited at the trust dialog.

`jig tag` accepts a closed review loop whose must-fix findings a fix unit
applied, with no second review: a row of the table "Closed review loops" may
have a fourth cell, the fix unit's ID. The review's findings file must exist,
and the fix unit's report must start with `OK`. Rows of three cells, and rows
with an empty fourth cell, are checked as before.

`jig run-check`, at the time cap or a stop signal, sends SIGTERM to the
command's process group and then waits until no process of the group is left,
up to 30 seconds, before SIGKILL, so that a cleanup in a child of the shell can
finish. It skips a process entry whose name is not UTF-8 or cannot be parsed,
instead of ending the wait. `make real-start` leaves nothing behind: at its end
it stops the sessions of the run and waits until their processes are gone,
removes its folders and their entries in Claude Code's state file, and puts the
approved worktree back where it was. Its folders and those of the tests are
named `jig-test.*` in the temporary directory.

The stall check of `jig orch` reads the activity files of a project that it
waits on in the home of the orchestrator account, `ORCH_ACCOUNT` of the conf
file, `orchestrator` when the conf file names none. `jig batch` stops with exit
15 on a must-fix or should-fix finding that it cannot count, written as a table
row or a heading of another form, and names its line.

The templates of `jig new`: `ORCHESTRATOR.md` gives the four-cell row of
"Closed review loops"; it and `prefs.md`, the owner's preferences that `jig new`
puts into it, show each celebration at
the top of the reply to Eric's next message, and not before, keep each one not
yet shown as an Open item of `state.md`, and put first the celebrations, then
the unanswered question, then the summary after a gap of about an hour.

Files and formats: changed files: `lib/jig_trust.py`, `libexec/jig-batch`,
`libexec/jig-orch`, `libexec/jig-report`, `libexec/jig-run-check`,
`libexec/jig-start-worker`, `libexec/jig-tag`, `prefs.md`, the template
`ORCHESTRATOR.md` under `templates/new/`, and `tests/real_start.py`; new file:
`tests/real_start_end.py`. The table "Closed review loops" of the status file
takes an optional fourth cell; a table of three cells reads as before. The
other formats are unchanged.

Migration: a host and its projects move from 0.9.0 to 0.9.1 in this order.

1. As the orchestrator account, run `jig upgrade 0.9.1`. It installs 0.9.1
   under `/opt/jig/0.9.1/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.9.1` as the orchestrator
   account. It sets `JIG_VERSION=0.9.1` in the conf file of the project in each
   role account, and refuses while a unit holds a lock. Check in each account
   that the conf file of the project reads `JIG_VERSION=0.9.1`.
3. Restart each project's orchestrator loop, so that it loads the new trust
   step and stall check: let the session finish its step, then, from a shell of
   the orchestrator account outside the session, run `jig orch <project> stop`
   and then `jig orch <project> start`. The start marks the `-dev` clone and
   each folder of the orchestrator's sessions, a folder that its list holds
   twice too, and prints a trust line for each mark it sets or cannot set. A
   line that ends in `not marked` names a folder whose session will wait at the
   dialog. A loop that is not restarted keeps the 0.9.0 code.
4. Nothing more for the specwriter and implementer accounts: the next `jig
   start` of a unit in each sets the marks with the new step, with a trust line
   for each.
5. From now on an orchestrator may close a review loop through a fix unit, with
   a row of four cells in "Closed review loops":
   `| <document path> | <fix commit> | <review ID> | <fix ID> |`. The second
   cell is the fix unit's commit, whose document is tagged, not the review's.
6. Copy the new rules of the templates by hand into the project's own
   `ORCHESTRATOR.md`: the four-cell row, and when and in which order to show
   celebrations. `jig upgrade` changes no file of a project's
   repo.

Requested by: another project, for the changes of `jig report` and `jig batch`;
the rest: found in the use of 0.9.0 and in the code review of the line.

Units: 0 minor, 3 patch, 7 none

## 0.9.0

What changed: Claude Code asks whether a folder can be trusted the first time a
session works in it, and a session that jig starts would wait at that dialog with
nobody to answer it. jig now sets the answer first, in Claude Code's state file of
the account: the key `hasTrustDialogAccepted`, set to true in the entry of the
folder, also for each folder that a session gets with `--add-dir` (Claude Code
2.1.326 reads that key there and then shows no dialog for the added folder).
`jig start` marks the `-dev` clone and each folder it passes, in the worker account;
`jig orch` marks the orchestrator's folders at its start and before each new
session; `jig new` marks the orchestrator's `-dev` clone, and its block marks the
`-dev` clone of each account where it makes one. Each prints a line `trust
<account>: <value>`, the value trusted, kept or not marked, and one more line that
names the file when it cannot set the mark; that line does not change the exit
code. The step writes a new file, syncs it to disk, renames it into place and reads
it back.

A project can give the sessions of an account more folders in a section
`## Directories` of its kickoff record, one line `<account>: <folder>` each, for
the accounts orchestrator, specwriter and implementer. `jig start` reads the section
at the newest kickoff tag on origin and passes those folders with `--add-dir`; a
line it cannot read is ignored, with one line on stderr. Before anything changes,
it refuses a folder that is not in the approved list of the account. A conf file
without `ORCH_ACCOUNT`, `SPEC_ACCOUNT` or `IMPL_ACCOUNT` gives that account its own
word in that list. `jig validate prompt` accepts a READ path in a folder that the
section gives the prompt's account; a path under the reference directory stays
refused while the clean room is on. It also refuses, with one line, a ROLE section
that splits `Spec tag:` over two lines, and `jig start` refuses such a prompt
through it.

The supervisor loop, `jig orch`, no longer appends the event `hourly update`; an
hour with no change still gets its `idle:` line in the project's updates log, and
dated Open items still give their reminders. It reads `BRANCH` of the conf file at
each report poll: after a move to a new version line it logs the move, fetches the
new line, and announces only the reports of that line made after the loop started.

`jig report` accepts a product commit that any origin branch of the product holds
when the product has no branch of the conf's name yet. With that branch, and for
`-dev`, the check is as before. The refusal names the branches it read.

The templates of `jig new`: `ORCHESTRATOR.md` and `handoff.md` roll over only when
`jig ctx` exits 3 or 4, never at a batch boundary; at each batch boundary, before
the next batch, the orchestrator runs `jig changelog --since <pinned>` and `jig
upgrade <project> <version>`, and never leaves the upgrade in `handoff.md`. They
name no hourly update: an update comes as the first message of each session, and
when a result changes what Eric expects or something needs him, never by the clock.
The kickoff part asks for the section `## Directories`, and the orchestrator row of
the `CLAUDE.md` template allows the read-only look at another project's
orchestrator at a stall line. `make real-start` fails at the dialog of an added
folder and reads each trust mark back.

Files and formats: new files: `lib/jig_trust.py`, `lib/jig_spec_tag.py`. Changed
files: `lib/jig_dirs.py`, `libexec/jig-new`, `libexec/jig-orch`,
`libexec/jig-report`, `libexec/jig-start`, `libexec/jig-start-worker`,
`libexec/jig-validate`, the templates `block.sh.in`, `block-existing.sh.in`,
`CLAUDE.md`, `ORCHESTRATOR.md` and `handoff.md` under `templates/new/`, and
`tests/real_start.py`. New format: the section `## Directories` of the kickoff
record. The event log no longer holds the line `hourly update`; its other lines
are unchanged.

Migration: a host and its projects move from 0.8.2 to 0.9.0 in this order.

1. As the orchestrator account, run `jig upgrade 0.9.0`. It installs 0.9.0
   under `/opt/jig/0.9.0/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.9.0` as the orchestrator
   account. It sets `JIG_VERSION=0.9.0` in the conf file of the project in each
   role account, and refuses while a unit holds a lock. Check in each account
   that the conf file of the project reads `JIG_VERSION=0.9.0`.
3. Restart each project's orchestrator loop, so that it loads the new
   supervisor: let the session finish its step, then, from a shell of the
   orchestrator account outside the session, run `jig orch <project> stop` and
   then `jig orch <project> start`. The start marks the `-dev` clone and each
   folder of the orchestrator's sessions, and prints a trust line for each mark
   it sets or cannot set, none for a mark that is there already. A line that
   ends in `not marked` names a folder whose session will wait at the dialog. A
   loop that is not restarted keeps the 0.8.2 code.
4. For a project that `jig new` made, run `jig new <project>` again as the
   orchestrator account, with `--existing` when the project was made with it.
   It keeps every file that exists, its block too, and marks the
   orchestrator's `-dev` clone, with its trust line. For a project that `jig
   new` did not make it refuses and changes nothing; the loop start above has
   marked the same clone.
5. Nothing more for the specwriter and implementer accounts: the next `jig
   start` of a unit in each marks its `-dev` clone and each folder it passes,
   with a trust line for each.
6. Copy the new rules of the templates by hand into the project's own
   `ORCHESTRATOR.md` and `handoff.md`: the rollover only at `jig ctx` exit 3 or
   4, the upgrade at the batch boundary, and no hourly update. `jig upgrade`
   changes no file of a project's repo.

A known case: the trust step names the entry by the folder's path as written,
with no symbolic link followed, so a folder whose path holds a symbolic link can
still bring the trust dialog.

Requested by: another project, for the change of `jig report`, whose product had
no branch of its version line yet; the rest: Eric, through the spec.

Units: 1 minor, 4 patch, 3 none

## 0.8.2

What changed: the pre-commit hook that `jig start` installs in a product clone
now refuses a commit only for a private term that the commit adds, not for one
that the product already held. `jig terms check <project>` takes two new
options for it: `--staged <work tree>` reads only the lines and path names that
the staged change adds, and `--message <file>` reads a commit message. Without
them the command checks the whole product as before. The hook runs the staged
check when the project's jig is 0.8.2 or newer, and the whole check with an
older jig. A new commit-msg hook checks the message of each commit for the
private terms. It is the same file as the pre-commit hook, told apart by its
second line `# jig commit-msg hook`; `jig start` and `jig new` install it,
exclude it from the product and remove it as they do the pre-commit hook, and
leave alone a hook that the product keeps or tracks itself. The hooks and lint A
find the `-dev` clone of a linked work tree in any directory, through
`git rev-parse --git-common-dir`.

The staged check counts the new content of a path whose type changes (a file to
a link or a submodule, or back) in full, and no longer refuses such a commit
when it adds no term. It reads submodules in one form whatever `diff.submodule`
says, and shows a new submodule also when `diff.ignoreSubmodules` or the
project's `.gitmodules` would hide it. A new file in a directory that the head
commit already holds no longer counts a term in that directory's name; a new
directory, and a new or renamed file name, still count.

Files and formats: changed files: `hooks/pre-commit`, `libexec/jig-terms`,
`libexec/jig-start-worker`, `libexec/jig-start`, `libexec/jig-new`,
`lib/jig_clones.py`, `README.md`. A clone gets the new file `hooks/commit-msg`
in its git directory. The output of `jig terms check` without the new options
is unchanged.

Migration: a host and its projects move from 0.8.1 to 0.8.2 in this order.

1. As the orchestrator account, run `jig upgrade 0.8.2`. It installs 0.8.2
   under `/opt/jig/0.8.2/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.8.2` as the orchestrator
   account. It sets `JIG_VERSION=0.8.2` in the conf file of the project in each
   role account, and refuses while a unit holds a lock. Check in each account
   that the conf file of the project reads `JIG_VERSION=0.8.2`.
3. Nothing more: the next `jig start` of a unit installs the new pre-commit hook
   and the commit-msg hook in its clones. The supervisor loop, `jig orch`, runs
   no changed code, so it needs no restart.

Requested by: another project, whose product already held a private term, so
that the 0.8.1 hook refused each of its commits.

Units: 0 minor, 2 patch, 26 none

## 0.8.1

What changed: the screen reader of the supervisor loop, `jig orch`, now takes
the top rule of Claude Code's input box as a rule also when Claude Code draws
the session name into it, as it does for a session started with
`--remote-control`, which every `jig orch` session is. In 0.8.0 it did not, so
the loop wrote `idle` into `orch/activity` while the orchestrator session ran a
turn, a project that waited on it with `wait-on` got a stall line and never a
resumed line, and the reader of the input box fell back to the last lines of
the screen.

Files and formats: changed file: `lib/jig_tmux.py`. The formats of
`orch/activity`, `orch/waits` and `orch/events.log` are unchanged.

Migration: a host and its projects move from 0.8.0 to 0.8.1 in this order.

1. As the orchestrator account, run `jig upgrade 0.8.1`. It installs 0.8.1
   under `/opt/jig/0.8.1/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.8.1` as the orchestrator
   account. It sets `JIG_VERSION=0.8.1` in the conf file of the project in each
   role account, and refuses while a unit holds a lock. Check in each account
   that the conf file of the project reads `JIG_VERSION=0.8.1`.
3. Restart each project's orchestrator loop, so that it loads the fixed screen
   reader: let the session finish its step, then, from a shell of the
   orchestrator account outside the session, run `jig orch <project> stop` and
   then `jig orch <project> start`. A loop that is not restarted keeps the 0.8.0
   reader. After the start, `jig orch <project> status` shows `busy` on its
   activity line while the session runs a turn.

Requested by: none; found in the use of 0.8.0.

Units: 0 minor, 1 patch, 1 none

## 0.8.0

What changed: the supervisor loop of each orchestrator, `jig orch`, now writes
its project's activity to the file `orch/activity` under
`~/ws/reviews/<project>/`, once a minute: one line of three tab-separated
fields, the state, since when it holds and when the line was written. The state
is `unit` while a unit of the project holds its lock in `/run/jig/lock` and is
younger than 3 times its expected minutes, `down` while the orchestrator session
is not live, `busy` while the session runs a turn, and `idle` otherwise, also
while a dialog shows. The time a state began is kept across a restart of the
loop when the old file holds the same state and is fresh. Every end of the loop,
whatever its cause, writes `down`. `jig orch <project> status` prints the
activity line after its other lines.

An orchestrator that waits on another project of the host now says so with
`jig orch <project> wait-on <other> <what>`, which writes the line of that
project into `orch/waits` (the other project, since and what, split by tabs);
the same `<what>` keeps its since. `jig orch <project> wait-on <other> --clear`
removes the line, and `wait-on` alone lists the waits with the activity of each
other project. `wait-on` refuses, and makes nothing, when the `orch/` directory
of either project is missing, and warns when the activity file of the other
project is missing or stale, as it is for a project whose loop runs a jig older
than 0.8.0. Once a minute the loop reads its waits. When the other project has
been `idle` or `down` for the stall time, it appends the event line
`stall: <other> <state> since <HH:MM> (waits on: <what>)`, with the date before
the time when it is not today. A missing, unreadable or stale activity file
counts as `down`. When the other project runs a unit, or is busy on 3 activity
polls in a row, so that a short turn does not end the stall, the loop appends
`resumed: <other> <state>`, and a later stall gets a new stall line. The stall
time is the key `ORCH_STALL_MINUTES` of `/srv/jig/host.conf`, a whole number of
1 or more, and 15 minutes when the key is missing; a bad value, or a host
config that cannot be read, is logged at the start of the loop and gives 15.
`jig orch <project> status` prints one line for each wait.

`jig orch <project> rollover` lets the orchestrator session end itself, so
that the loop starts the next session as on any exit, and the session no
longer has to ask Eric to type `/exit`. It sends SIGTERM to the pane's process
only, prints one line first and does not wait. It refuses, and signals
nothing, when no loop runs, when the session is not live or not the loop's own,
when the pane's process does not run with the session ID that the loop gave
it, or when the caller does not run inside that pane. The session first stops
its background shells and its watcher, because a shell that still runs can carry
the old session on beside the new one.

When the loop ends, at a stop, at the third exit in 10 minutes or at a session
it may not start, it now writes its state down, looks for forks of its last
session at once and again a fork window later (`JIG_ORCH_FORK_WINDOW`, 60
seconds unless set), and only then frees its lock. Before, it looked once at
the third exit and not at all at a stop, so a fork of the last session that
showed up after a stop was never ended, and the next start ran a second
orchestrator beside it. `jig orch <project> stop` therefore waits for the lock
30 seconds plus the fork window before it kills the loop, and when no loop
runs, or the loop had to be killed, the stop takes both looks itself. A stop
now takes at least the fork window. `jig orch <project> status` shows the
reason the loop ended as its last line, not the lines of the two looks.

The orchestrator template, `templates/new/dev/impl/orch/ORCHESTRATOR.md`, has a
new section "Waiting on another project": `wait-on` and its `--clear`, and what
to do at a stall line (read the other orchestrator's screen and the Current part
of its `state.md`, read only, and tell Eric what blocks it and whose step it
is) and at a resumed line (nothing more). Its rollover items now end the
session with `jig orch <project> rollover` after stopping every background
shell and the watcher, and a new item says to end the session only that way. A
batch now starts detached, with `setsid nohup jig batch ...` and its output in
a file under `orch/`, so that it is no background shell of the session and a
rollover leaves it running; the handoff names the batch file, the output file
and the pid of `jig batch`, and the fresh session follows that batch instead of
starting a second one.

`jig new <project> --existing` sets up a project whose product repository
already exists on GitHub, under the GitHub owner of the host config and with
the project's name. It writes the sidecar as the plain form does, and no file
into the product: no product tree, no lint A files, no CI workflow, no first
product commit and no hook. Its block has a form of its own,
`templates/new/block-existing.sh.in`. The block first checks that the product
repository exists and what stands at the place of the product clone in the
orchestrator and implementer accounts, and stops with one line before any
change when it finds something it may not keep. Then it makes and pushes only
the sidecar repository, adds the read-only deploy keys of the product for those
two accounts, and in each of them clones the product, keeps a clone whose
origin is already the block's URL, or sets that URL as the origin of a clone of
the same repository. A clone whose origin is a local repository on the host is
repointed only when its branches and tags equal GitHub's both ways, each at
the same commit, with `HEAD` and `refs/pull/` left out of the compare; a ref
that only one side holds, or that points at another commit, stops the block
with the first such ref in byte order. The local repository is never changed.
`jig start` installs the pre-commit hook in each product clone it uses. A run
of either form for a project that the other form made keeps what exists, and
any other second word is a usage error.

`jig trace gen` and lint A now read the comments of Rust files (`.rs`) and of C
files and headers (`.c`, `.h`), with one reader for comments that start with
`//` or `/*`. A Rust or C file is known by its name alone. The reader skips
strings, character constants and Rust raw strings, follows nested block
comments in Rust and backslash continuations in C, and counts lines at newlines
only. `jig trace gen` ties a comment on a line of its own to the next line of
code, or to the file, and a comment after code to that line, as it does for
Python and shell. A file whose block comment or string is still open at its
end cannot be read: `jig trace gen` fails with one line for each such file,
saying it is not Python, shell, Rust or C, and lint A then reads every line of
it. Lint A now reads only the comments of such files, and no longer their code
and strings, and its step and case labels are matched after the comment signs.
`jig trace form` names the Rust method or the C function a change falls in,
through new rows of `share/trace-diff.gitattributes` (`*.rs diff=rust`, `*.c`
and `*.h diff=cpp`).

`jig trace gen` now reads `specs/id-map.tsv`, as `jig trace check` does: an old
ID in a comment is written into the trace as the new IDs of its row, in their
order, and an ID that the map drops gives no entry, alone, or nothing beside
another. A second run with the same map changes no byte, and a run after a
change of the map replaces the IDs of an entry in place. A map that cannot be
read stops `jig trace gen` with its one line before it reads any file, so it
writes nothing. With no map, `jig trace gen` works as before. The completeness
check of `jig trace check` now reports an ID that two matches give at the line
of its first match.

The `CLAUDE.md` that `jig new` writes into the sidecar has a new section
"Commit message standard", right after "Comment standard": how a commit
message of the product reads, for a maintainer who has never seen the process.
`jig validate prompt`, and so `jig start`, now refuses a prompt whose first line
names the implementer account when its ROLE line does not name both
"Comment standard" and "Commit message standard", with one line for each name
that is missing. The prompt template names both.

`jig start` now accepts `Spec tag: kickoff-rN` on the ROLE line of an
implementer unit while origin holds no spec tag, and puts the approved worktree
at that kickoff tag, so that a project can run implementer units between its
kickoff and its first spec tag. Once origin holds a spec tag, such a start is
refused with a line that names the spec tag found, because the ROLE line must
then name the approved spec.

Tests: the tests of the orchestrator loop, the release and the status line no
longer depend on wall-clock margins, and the tests of `jig new --existing`
cover both sides of the ref compare.

Files and formats: new: `orch/activity` and `orch/waits` under
`~/ws/reviews/<project>/`, in the forms above; the event lines `stall:` and
`resumed:` of `orch/events.log`; the optional key `ORCH_STALL_MINUTES` in
`/srv/jig/host.conf`; the environment variables `JIG_ORCH_ACTIVITY` (seconds
between activity polls, 60) and `JIG_ORCH_STALL_SECONDS` (the stall time in
seconds, in place of the key); the template `templates/new/block-existing.sh.in`.
Changed: the output of `jig orch <project> status` (the activity line and one
line for each wait); the commands `jig orch <project> wait-on` and
`jig orch <project> rollover`, and the option `--existing` of `jig new`, all new;
the form of the ROLE line of an implementer-account prompt; the failure line of
`jig trace gen` for a file it cannot read. Changed files: `lib/jig_tmux.py`,
`lib/lint_a.py`, `jig-new`, `jig-orch`, `jig-start`, `jig-start-worker`,
`jig-trace`, `jig-validate`, `share/trace-diff.gitattributes`, `README.md`,
`templates/prompt.md`, and the templates of `jig new`: its `README.md`, the
sidecar's `CLAUDE.md` and `impl/orch/ORCHESTRATOR.md`. The formats of the conf
files, `checks.tsv`, the reports, the trace and the ledger are unchanged.

Migration: a host and its projects move from 0.7.0 to 0.8.0 in this order, and
no unit of a project runs before step 4 is done for it. A project still on
0.6.0 or earlier first takes the steps of the 0.7.0 entry.

1. As the orchestrator account, run `jig upgrade 0.8.0`. It installs 0.8.0
   under `/opt/jig/0.8.0/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.8.0` as the orchestrator
   account. It sets `JIG_VERSION=0.8.0` in the conf file of the project in each
   role account, and refuses while a unit holds a lock. Check in each account
   that the conf file of the project reads `JIG_VERSION=0.8.0`.
3. Take the section "Commit message standard" of the template `CLAUDE.md`,
   `/opt/jig/0.8.0/templates/new/dev/CLAUDE.md`, into the common part of the
   project's `CLAUDE.md`, right after "Comment standard", in one `-dev` commit,
   pushed. A project made before 0.8.0 does not get it by itself, and the
   prompts of the next step point at it.
4. Before the first `jig start` of the project on 0.8.0, add "Commit message
   standard" beside "Comment standard" on the ROLE line of every waiting prompt
   whose first line names the implementer account: the prompts of the rows of
   each batch file, pre-check and review prompts among them, and every prompt
   drafted for a later unit. `jig start` refuses such a prompt that lacks the
   name, and `jig batch` then stops at that row.
5. Take the new section "Waiting on another project" and the changed items on
   the rollover and on running a batch of the template
   `/opt/jig/0.8.0/templates/new/dev/impl/orch/ORCHESTRATOR.md` into the
   project's `impl/orch/ORCHESTRATOR.md`, with `@PROJECT@` replaced by the
   project's name, in one `-dev` commit, pushed. The next session reads it as
   its first message, so this comes before the restart of the loop.
6. Restart each project's orchestrator loop, so that it runs the 0.8.0 code
   and writes its activity file: first let the session finish its step, stop
   its background shells and its watcher, and write its handoff; then, from a
   shell of the orchestrator account outside the session, run
   `jig orch <project> stop` and then `jig orch <project> start`. The loop that
   this stop ends still runs the 0.7.0 code, which does not look for forks at a
   stop, so between the two commands check that no process resumes the old
   session, the Claude Code session ID in `orch/session-ids` (for example with
   `pgrep -af -- --resume`), and end one that does before the start. From then
   on each stop waits the fork window and looks twice, so it takes about a
   minute longer than in 0.7.0. Check that `~/ws/reviews/<project>/orch/activity`
   is fresh after the start.
7. Use `jig orch <project> wait-on` only for another project that has had
   step 6: a project whose loop writes no activity file counts as `down`, so a
   wait on it gives a stall line after the stall time, and `wait-on` warns.
8. A product that holds a copy of `share/trace-diff.gitattributes` or
   `lib/lint_a.py` takes the 0.8.0 file from `/opt/jig/0.8.0/` in its next
   product commit, with its ledger entry. With the new `lib/lint_a.py`, lint A
   reads only the comments of the product's Rust and C files and matches the
   step and case labels there, so run the product's `make check` before that
   commit and fix the comments it names.
9. A project with `specs/id-map.tsv` whose trace `jig trace gen` wrote before
   0.8.0: its next run of `jig trace gen` writes the mapped IDs in place of the
   old ones in each entry it touches, and fails with one line on a map that
   cannot be read. Run `jig trace check` after that run, and commit the trace
   with the ledger entry of that unit.
10. Optional, for a host: set `ORCH_STALL_MINUTES=<n>` in `/srv/jig/host.conf`,
    a whole number of 1 or more, when a stall should be reported sooner or
    later than after 15 minutes.

A note for a host whose `/etc/login.defs` sets `SYSLOG_SG_ENAB yes`: there `sg`
does not replace itself with the command it runs, so the process of the
orchestrator's pane is `sg`, not Claude Code. `jig orch <project> rollover` then
refuses every time, and the session must end another way, for example by a
person typing `/exit` in it.

Requested by: Eric; the Rust and C comments and `jig new --existing`: feature
requests of other projects.

Units: 7 minor, 1 patch, 10 none

## 0.7.0

What changed: `jig start` now sets `core.hooksPath` of a product clone to
`hooks` when the product tracks files in `hooks/` and no git config scope sets
the value yet. Such a product's own `make check` sets the same value at its
first run, and from then on git no longer runs a hook in `.git/hooks`, so a hook
that `jig start` had put there would stop the term check before a commit
without a word. The value is set in the local config of the clone before the
hook path is read; a value from any scope stays as it is, and a refused start
keeps the value it set. A pre-commit hook at the hook path that the product
tracks belongs to the product: `jig start` leaves it alone, writes no hook there
and adds nothing to the exclude file. An untracked hook there that is not jig's
is refused, as before.

`jig wait <project> <ID> --expected <minutes>` gives a running unit a new
expected time. It puts the minutes, a whole number above 0, into the file
beside the unit's lock in the place of the old value, then waits as without the
option. Every wait that already runs reads the file again at each poll, so the
timeout, three times the expected time since the session started, moves for
them too, and a running `jig batch` follows the new value with no change of its
own. The file is written whole under another name and then renamed, with mode
664, so a reader never sees half a value; a file that holds no valid value keeps
the last one. With `--expected` and no lock for the unit, `jig wait` refuses and
writes nothing, even when the report is already on origin.

The product clone inside the `-dev` clone, the place of the releases before
0.6, is no longer found by any tool, by jig's pre-commit hook or by the
dispatcher `jig`. `other_clone` in `lib/jig_clones.py` looks only beside the
clone, the hook looks for the `-dev` clone only beside the product clone, and the
dispatcher takes the project from a product clone only when its `-dev` clone is
beside it. A product clone left inside a `-dev` directory still runs the
version that project pins, because the dispatcher takes the project from the
`-dev` directory that holds the working directory first.

Heavy checks: a row of `checks.tsv` may have an optional fifth column, its
weight, `heavy` or `light`; a row with 4 fields, or with an empty fifth field,
is light. Several projects share one host, and a heavy row, such as a full
build with every test, uses all of its cores; when too many run at once, each
runs slower and can pass its time cap with correct code. So the host config
`/srv/jig/host.conf` may set `HEAVY_SLOTS`, the number of heavy rows that may run
at once on the host; with no such key there is no limit. A heavy row in
`jig run-check` first takes a free slot, one of the files `1` to `<n>` in the slot
directory `/run/jig/heavy`, by an exclusive lock that the kernel frees when the
process ends, however it ends. While every slot is held it prints one line that
names the project, unit and row of each holder, tries again every 5 seconds, and
prints the slot it took after the wait. The wait does not count toward the
row's time cap: the cap starts when the command starts, and the output gains a
line `wait: <n>s` before the wall line. A command that runs while its process
tree holds a slot gets `JIG_HEAVY_SLOT` in its environment, and a heavy row
inside it runs at once, since waiting for a slot that its own tree holds would
wait for ever. A host config that exists but cannot be read, and a value of
`HEAVY_SLOTS` that is not a whole number of 1 or more, refuse a heavy row with one
line; a light row does not read the host config.

`jig run-check` now handles SIGTERM, SIGHUP and SIGINT for every row, light or
heavy: it ends the whole process group of the command, frees its slot and exits
128 plus the signal number. A stopped run writes no exit file, because it has no
result. jig's pre-commit hook does the same for its term check: a heavy `terms`
row waits for a slot there too, and a signal while it waits stops the hook
without a slot. The hook keeps its own copy of the row reader and the slot
code, because it cannot import from jig's tree; one set of tests runs on both.

`jig release prepare` now reads every row of `checks.tsv` with the same reader as
`jig run-check`, cap and weight included, also a row of another account: a bad
cap on a row of any account now refuses, where 0.6.0 checked only the rows of
the implementer account. A heavy row may wait for a slot during prepare, and the
lines about the wait are printed as they come.

`jig new` refuses a lone product clone, one with no `-dev` clone beside it, with
one line that now also says how to recover: when a stopped `jig new` left it,
remove it and run `jig new` again.

Files and formats: new: `lib/jig_checks.py`, the row reader of `checks.tsv` and
the slot code. New formats: the optional fifth column of `checks.tsv`; the key
`HEAVY_SLOTS` in `/srv/jig/host.conf`; the slot directory `/run/jig/heavy`, mode
2775 with the group `jig` and no sticky bit, which the first heavy run makes when
it is missing, and its slot files, mode 664, each with one tab-separated line of
its last holder: project, unit, row, account, start and process ID; the
environment variable `JIG_HEAVY_SLOT`. Changed: the output of `jig run-check`
(the wait lines and the line `wait: <n>s`) and its exit codes on a signal; the
file of the expected minutes beside a unit's lock, which `jig wait` now
rewrites, mode 664. Changed files: `bin/jig`, `hooks/pre-commit`,
`lib/jig_clones.py`, `lib/jig_units.py`, `jig-new`, `jig-privacy`,
`jig-recompute`, `jig-release`, `jig-report`, `jig-run-check`,
`jig-start-worker`, `jig-terms`, `jig-trace`, `jig-upgrade` and `jig-wait`,
`README.md`, the `Makefile`, and the template `CLAUDE.md` of the `-dev` clone of
`jig new`, whose section "Checks" has one new sentence on the weight column and
the heavy slots. The formats of the conf files, reports and the trace are
unchanged.

Migration: a host and its projects move from 0.6.0 to 0.7.0 in this order, and
no unit of a project runs before its first `jig start` on 0.7.0. A project still
on 0.5.1 or earlier first takes the steps of the 0.6.0 entry.

1. Before the upgrade, check in every account that the clones of each project
   are siblings, the product clone `<project>` beside `<project>-dev` and not
   inside it. 0.7.0 no longer finds a product clone inside the `-dev` clone, so
   a project whose clones are still nested stops working with it. Move such
   clones first, with the move and the `-dev` commit of the 0.6.0 Migration.
2. As the orchestrator account, run `jig upgrade 0.7.0`. It installs 0.7.0
   under `/opt/jig/0.7.0/` and points `/opt/jig/current` to it.
3. For each project, run `jig upgrade <project> 0.7.0` as the orchestrator
   account. It sets `JIG_VERSION=0.7.0` in the conf file of the project in each
   role account, and refuses while a unit holds a lock. Check in each account
   that the conf file of the project reads `JIG_VERSION=0.7.0`.
4. Before the first `jig start` of a project on 0.7.0, run
   `git ls-files -- hooks/` and `git config core.hooksPath` in the product
   clone of each worker account. When the first prints a path and the second
   prints nothing, that start sets `core.hooksPath` to `hooks`, and git then runs
   the pre-commit hook in `hooks/` of the product clone, not the one in
   `.git/hooks`. If the product tracks `hooks/pre-commit`, that file is the
   product's, `jig start` writes no hook, and jig's term check before a commit
   runs only if the product's own hook runs it; if an untracked pre-commit hook
   that is not jig's sits there, the start is refused. Decide what each clone
   needs from that result before the start.
5. Take the new sentence of the section "Checks" of the template `CLAUDE.md`,
   `/opt/jig/0.7.0/templates/new/dev/CLAUDE.md`, into the common part of the
   project's `CLAUDE.md`, in one `-dev` commit, pushed. A project made before
   0.7.0 does not get it by itself, and a unit that meets a waiting row should
   find the rule in its own `CLAUDE.md`.
6. A product that holds a copy of `lib/jig_clones.py`, which `jig new` or the
   0.6.0 Migration put there, takes the file
   `/opt/jig/0.7.0/lib/jig_clones.py` in its next product commit, with its
   ledger entry, so that no copy still looks at the nested place. Nothing breaks
   before that: the copy only finds `terms.txt` for lint A, and the place beside
   wins there.
7. Add the fifth column to a row of `checks.tsv` only after every account of
   the host runs 0.7.0 for that project, each worker account has had a
   `jig start` on 0.7.0, which writes the 0.7.0 hook into its product clone, and
   the project's own tools that read `checks.tsv` accept a fifth field. 0.6.0
   refuses a row with 5 fields in `jig run-check`, `jig release` and the hook, so
   a weight column added too early makes every check refuse.
8. Optional, for a host: set `HEAVY_SLOTS=<n>` in `/srv/jig/host.conf`, a whole
   number of 1 or more, and add the line `d /run/jig/heavy 2775 root jig -` to
   the tmpfiles config of jig, `/etc/tmpfiles.d/jig.conf`, so that the slot
   directory exists from boot with the group `jig`; it has no sticky bit, so
   that an account can open a slot file that another account made. Check that
   `/srv/jig/host.conf` can be read by every role account, because a host config
   that cannot be read refuses every heavy row.
9. Run a heavy row as a background command in a unit, not as a foreground tool
   call, because its wait for a slot has no limit and a foreground call can time
   out. A heavy `terms` row makes every commit wait behind the full builds of the
   host, so keep that row light.

Requested by: Eric; the heavy checks: a feature request of another project.

Units: 2 minor, 2 patch, 4 none

## 0.6.0

What changed: the two clones of a project in an account, the product clone and
the `-dev` clone, are now siblings: they sit side by side in one directory, the
product clone named after the project and the `-dev` clone with the same name
and `-dev` added. No clone is inside the other. Releases before 0.6 kept the
product clone inside the `-dev` clone; that place still works, so a project
whose clones have not moved yet keeps running, but only when no product clone
sits beside the `-dev` clone. Once the clone beside it exists, a leftover copy
inside the `-dev` clone is never used.

One function, `other_clone` in the new module `lib/jig_clones.py`, finds the
other clone of a project: the product clone of a `-dev` clone, and the `-dev`
clone of a product clone. It looks beside the clone first and at the old
nested place only when nothing is beside it. `jig trace`, `jig terms`,
`jig privacy`, `jig recompute`, `jig report`, `jig release`, `jig upgrade`,
the hook install of `jig start` and lint A all use it, and a missing clone is
one line on stderr. `jig start` passes the text of the module to the worker
side of the start as an option, because that side runs from standard input and
imports only the standard library. Lint A finds
`terms.txt` in the `-dev` clone that `other_clone` names, unless `LINT_TERMS`
names another file.

jig's pre-commit hook and the dispatcher `jig` have their own copy of the same
rule, because the hook is copied into clones of accounts that cannot read jig's
tree, and the dispatcher must find the project before it knows which installed
tree to load. The hook finds the `-dev` clone beside the product clone, and its
`checks.tsv`; the dispatcher takes the project from a product clone beside its
`-dev` clone, as it already did from a `-dev` clone. One table of layouts in
the tests runs on the function, the hook and the dispatcher, so the three
copies stay equal.

The `--add-dir` list that `jig start` gives a session holds the product clone
for the spec writer, the implementer and the reviewer, because the product clone
now sits outside the repo the session works in; an account without a product
clone gets no entry for it. The orchestrator's list does not hold it.

`jig new` makes the two seed clones as siblings, both built in one scratch
directory and moved into place with the product clone first, so that an
existing `-dev` clone always means that both are there and a rerun keeps them.
When a directory already sits at the place of the product clone with no `-dev`
clone beside it, `jig new` refuses with one line that names the directory and
writes nothing, rather than overwrite or adopt a tree it did not make. Its
templates follow the new layout: the `-dev` clone ignores no product
directory, the rows of `checks.tsv` and the `Makefile` name the product clone
beside the `-dev` clone, the `CLAUDE.md` of a new project states the path rule
of the two clones, and the block, the prompt template and the README do the
same. `jig new` copies `lib/jig_clones.py` into the product with the other
files of lint A.

Files and formats: new: `lib/jig_clones.py`, which the product of a new
project also gets with lint A. Changed: the layout of the clones in every
account, as above; `bin/jig`, `hooks/pre-commit`, `lib/lint_a.py`,
`lib/jig_dirs.py` (the `--add-dir` list), `lib/jig_trace.py`, `jig-new`,
`jig-privacy`, `jig-recompute`, `jig-release`, `jig-report`, `jig-start`,
`jig-start-worker`, `jig-terms`, `jig-trace` and `jig-upgrade`; the templates
of `jig new` (`README.md`, `block.sh.in`, and in the `-dev` clone `CLAUDE.md`,
`Makefile`, `checks.tsv` and `gitignore`) and the prompt template
`templates/prompt.md`. The formats of the conf files, `checks.tsv`, reports
and the trace are unchanged.

Migration: a host and its projects move from 0.5.1 to 0.6.0 in this order, with
no unit running other than the one of step 3. A project still on 0.5.0 first takes the steps of the 0.5.1
entry, among them the rename of the session file under
`~/ws/reviews/<project>/orch/` to `session-ids`.

1. As the orchestrator account, run `jig upgrade 0.6.0`. It installs 0.6.0
   under `/opt/jig/0.6.0/` and points `/opt/jig/current` to it.
2. For each project, run `jig upgrade <project> 0.6.0` as the orchestrator
   account. It sets `JIG_VERSION=0.6.0` in the conf file of the project in each
   role account, and refuses while a unit holds a lock. Check in each account
   that the conf file of the project reads `JIG_VERSION=0.6.0`. 0.6.0 still
   finds the nested product clone, so the projects run as before until the
   move below.
3. For each project whose product holds a copy of jig's lint A, which `jig new`
   put there, copy `lib/lint_a.py` and the new `lib/jig_clones.py` from
   `/opt/jig/0.6.0/` into the product's `lib/`, in one product commit with its
   ledger entry, made in a unit of the implementer account and pushed.
   The lint A of 0.5.1 reads `terms.txt` only from the directory that holds the
   product clone, which is no longer the `-dev` clone after the move. jig's own
   product has these files from 0.6.0 on.
4. Move each project's clones to siblings, one account at a time, in this
   order: the orchestrator account, then the spec writer account when it holds
   a product clone, then the implementer account last. In each account, pull
   both clones, then, in the directory that holds the `-dev` clone, move the
   product clone `<project>` out of the `-dev` clone into that directory under
   the same name, so that it sits beside `<project>-dev`. Check that git
   status is clean in both clones. A moved clone keeps its git config, with
   `core.hooksPath` where it is set; in a worker account the next `jig start`
   writes the 0.6.0 hook into the product clone.
5. In each project's `-dev` clone, make one commit, pushed, that changes every
   path that names the product clone inside the `-dev` clone to the clone
   beside it: the line of the product directory in `.gitignore` goes; the
   commands of the rows of `checks.tsv` and the `Makefile` that run in the
   product clone name it with `../` before its name; the comments and the
   `CLAUDE.md` rules that state the old place follow. For jig these are the
   `.gitignore` line of the product, the rows `make-check`, `mutants`,
   `ci-green`, `real-start` and `privacy` of `checks.tsv`, and the
   `jig trace check` line of the `Makefile` with its comment. Then pull that
   commit in each account. Between the move and this commit, a row that runs
   in the product clone fails, so no unit runs between them.
6. Take into each project's `CLAUDE.md` the path rule of the two clones from
   the template of `jig new`, when the project wants it, and name each path in
   a prompt from its repo name: `<project>-dev/...` in the `-dev` clone and
   `<project>/...` in the product clone beside it.

Requested by: Eric.

Units: 1 minor, 0 patch, 4 none

## 0.5.1

What changed: the supervisor `jig orch` now keeps the orchestrator's tmux
session across a rollover and across `jig orch <project> stop`, so that a tmux
client that is attached to the session stays attached.

The supervisor sets the tmux option `remain-on-exit` on the session, so the
pane stays, dead, when Claude Code exits. The session counts as live only when
its pane is not dead. When the session is gone, the supervisor starts the next
Claude Code session in a new tmux session, as before; when the session is
there with a dead pane, it starts the next Claude Code session in that same
pane with `tmux respawn-pane`, and the tee of the session goes on into the same
file. `jig orch <project> stop` ends Claude Code in the pane, with SIGTERM and
SIGKILL after 10 seconds, and leaves the tmux session with its dead pane; it
never kills the session. The next `jig orch <project> start` respawns the
pane. When the loop stops after three quick exits, it also leaves the session
with its dead pane.

Before it touches the session, the supervisor tests that the session is its
own, on two IDs: the tmux session ID, which stays the same across a respawn,
and the Claude Code session ID, which it reads from the start command of the
pane. Both must equal the IDs that it wrote at its last start or respawn.
`jig orch <project> start` refuses a session that is not its own and names it;
`jig orch <project> stop` ends the loop and leaves such a session as it is;
the loop respawns nothing in such a session, writes a line to
`supervisor.log`, and stops. `jig orch <project> status` prints the state of
the pane (`live`, `dead` or `none`) and whether the session is its own.

`jig ctx` takes the later of the creation of the tmux session and the start of
the pane's process as the start of the running session, so a Claude Code
session that is respawned in the same pane does not read the context figure of
the session before it and roll over at once.

`jig ctx` compares the start of the pane's process and the time of the context
figure to a fraction of a second, so a session started again in the same pane
no longer takes the figure of the session before it as its own and exits, even
within the same second.

The `ORCHESTRATOR.md` template of `jig new` asks for a celebration of every
release of every project, a patch release too, in the console and in
`updates.log`, sized by the version change: at most 5 lines for a patch, 12
for a minor release, 30 for a major release.

Files and formats: the file `session-ids` takes the place of the file
`session` under `~/ws/reviews/<project>/orch/`. It holds, on one line, the
tmux session ID and the Claude Code session ID of the session that the loop
started or respawned last, the same two words as the old file. Changed:
`jig-orch`, `jig-ctx` and the `ORCHESTRATOR.md` template of `jig new`.

Migration: a project moves from 0.5.0 to 0.5.1 in this order, as the
orchestrator account, with the session of the 0.5.0 supervisor still running.

1. Run `jig upgrade <project> 0.5.1`. It installs 0.5.1 under
   `/opt/jig/0.5.1/` when it is missing, and pins the project to 0.5.1, so that
   the stop and the start below run 0.5.1. A stop that runs 0.5.0 ends the
   session, and with it an attached client.
2. Before the restart, rename the session file and set `remain-on-exit` on the
   running session:
   `mv ~/ws/reviews/<project>/orch/session ~/ws/reviews/<project>/orch/session-ids`
   and `tmux set-option -w -t =<project>-orch: remain-on-exit on`. Without the
   rename, 0.5.1 finds no IDs and treats the session as not its own, so its
   start refuses; the rename also keeps the 0.5.0 loop, when it ends, from
   killing the session. Without `remain-on-exit`, the pane closes when Claude
   Code exits, and the attached client with it.
3. Restart the supervisor: `jig orch <project> stop`, and then `jig orch
   <project> start`. The stop leaves the session with a dead pane, and the
   start respawns the pane. `jig orch <project> status` then prints `pane
   live, its own`.
4. In each project's `ORCHESTRATOR.md`, take the paragraph on release
   celebrations from the template of `jig new`, when the project wants it.

Requested by: Eric.

Units: 0 minor, 2 patch, 7 none

## 0.5.0

What changed: this is the first release of the line 0.5. It moves the term
check in front of every commit, replaces the lines that the supervisor typed
into the orchestrator's session with an event file, and brings the status line
of Claude Code into jig.

jig has a pre-commit hook, `hooks/pre-commit`, that runs the term check before
each commit in a product clone. It runs the command of the row `terms` of the
project's `checks.tsv` from the root of the `-dev` clone around the product
clone, within the row's time cap, and refuses the commit when that command
fails, runs out of time, or when the row is missing. Its second line is the
marker `# jig pre-commit hook`. `jig start` installs the hook in the worker's
product clone before it starts the session, when `checks.tsv` holds the row
`terms`, and removes a hook with the marker when the row is gone; `jig new`
installs it in each product clone it makes. A hook that lies inside the work
tree is added to the clone's `.git/info/exclude`, so it never becomes a product
file; a hook file that the product tracks is left alone. `jig start` refuses, and writes nothing, when another pre-commit
hook is in the way or when the hook path lies outside the product clone. Before
it looks for the hook, `jig start` sets `core.hooksPath` to `hooks` in a product
clone that tracks a directory `hooks/` and has no hooks path yet. `jig
run-check` runs the row `terms` in the implementer account and in the spec
writer account alike, because both commit to the product.

The supervisor `jig orch` no longer types anything into the orchestrator's
session. It appends each event, in the form of the line it used to type, to
the event file `events.log` in the supervisor's directory `orch/` of the
project, once and in order, also while a dialog is open. Before it starts a
session it appends the line `start <session ID>`; when that append fails, the
session does not start. An append that fails is logged once and tried again at
the next poll, in order. The session reads the file with the new watcher `jig
orch <project> events`, which prints each line after the last `start` line and
then each new line as it comes, and ends with the session. `jig orch <project>
events --old` prints once the lines between the last two `start` lines, the
events of the session before, and exits. The waiting for an empty input box
that 0.4.1 added is gone with the typing.

`jig-statusline` is the status line of Claude Code, now part of jig. It shows
two lines: the user, role, branch, model and effort; then the run time, the
5-hour and weekly use with the pace, the host's health note and the model
policy warning. It also keeps the usage file for the host's tools, names the
tmux window, and writes the context figure that `jig ctx` reads. It reads its
two host paths from the host config file `/srv/jig/statusline.conf`; the
product holds no host value. A missing or unreadable config file only leaves
out the parts it would give, and the tool always exits 0, also on input of an
unexpected shape. It runs from `/opt/jig/current/`, so one install serves every
account and project.

`jig new` sets the `statusLine` command of each account's Claude Code settings
to `/opt/jig/current/libexec/jig-statusline` and adds no hook of another tool;
a `statusLine` with another command is replaced, and the settings file from
before the first change is kept as `settings.json.bak-new`. Its readback lists
each account's `statusLine` command. `MODEL_POLICY` now comes only from the
host config `/srv/jig/host.conf`: it has no default, and `jig new` refuses a
host config without it. The host config keys `STATUSLINE` and `SESSION_LOG` are
no longer read. jig's tools no longer ship message-of-the-day lines.

`jig tag` takes the approval tags of the product stage, `spec-X.Y` and
`spec-X.YrM`, besides the four phase forms; it refuses such a tag whose `X.Y`
is not the version line that units start from. `jig start` reads both forms on
the ROLE line of a prompt and checks them on origin. A spec tag word in no
known form is refused, and `spec-1.2.3` or `spec-1.2r1.4` is no longer read as
`spec-1.2`.

`jig trace check` no longer asks for the ledger entry of the product's head
commit when that commit is a release commit, with the subject exactly `Release
X.Y.Z`. So the check passes inside the one run of `jig release prepare`; the
next unit that commits to the product writes that entry first.

Fixes found when the line was reviewed: the standing prompt of the
orchestrator says to run one watcher only, to start it again at each notice
that it ended, and to act on a replayed event only when nothing shows it as
handled; the block of `jig new` sets `core.hooksPath` to `hooks` in each
product clone it makes when the product tracks `hooks/`; an inbox file is
recorded as announced only after its line is appended, so a stop between the
two announces it once at the next start; the status line counts a model or
workspace that is not an object as absent, and treats a reset time that is not
a valid clock time as unknown; `jig start` refuses a hook path outside the
product clone.

Files and formats: new `hooks/pre-commit`, `libexec/jig-statusline`, the
event file `events.log` (one event per line, as the supervisor used to type
it, and a line `start <session ID>` before each session), and the host config
file `/srv/jig/statusline.conf` (one `KEY=value` per line, with the keys
`HEALTH_FILE`, the result file of the host's health check, and `MODEL_POLICY`,
the host's model policy file; environment variables of the same names, and
`JIG_STATUSLINE_CONF` for another file, override them). Changed
`libexec/jig-orch` (the command `events`; the settings `JIG_ORCH_QUIET` and
`JIG_ORCH_BOX_CHECK` are gone), `lib/jig_tmux.py` (the input box reader and the
styled capture are gone), `libexec/jig-start`, `libexec/jig-start-worker`,
`libexec/jig-new`, `libexec/jig-tag`, `libexec/jig-trace`,
`libexec/jig-run-check`, `templates/new/block.sh.in`,
`templates/new/README.md`, `templates/new/dev/checks.tsv` (the row `terms`),
`templates/new/dev/impl/orch/ORCHESTRATOR.md` (the watcher as the first step
after each start), `README.md` and `Makefile`. In `/srv/jig/host.conf` the key
`MODEL_POLICY` is now required, and `STATUSLINE` and `SESSION_LOG` are no
longer read. Removed `share/motd.tsv`.

Migration: a host and each project move to 0.5.0 in this order.

1. Run `jig upgrade 0.5.0`.
2. Put the key `MODEL_POLICY` in `/srv/jig/host.conf`, with the path of the
   host's model policy file, before the next `jig new`; the keys `STATUSLINE`
   and `SESSION_LOG` may be removed.
3. Run the switch block: it writes `/srv/jig/statusline.conf`, mode 644, with
   `HEALTH_FILE` and `MODEL_POLICY`, and in each account whose Claude Code
   settings name the old host status line it keeps a copy of the settings file
   with the suffix `.pre-jig` and sets the `statusLine` command to
   `/opt/jig/current/libexec/jig-statusline`. Its readback lists each settings
   file with its `statusLine` command.
4. Restart each project's supervisor, `jig orch <project> stop` and then `jig
   orch <project> start`, so that it writes the event file instead of typing.
5. In each project's `impl/orch/ORCHESTRATOR.md`, take the watcher step from
   the template of `jig new`: the first thing after each start of the session
   is one background watcher, `jig orch <project> events`, through the harness
   tool that gives a turn for each new line (in Claude Code, the Monitor tool),
   and a single read of `jig orch <project> events --old` for the events of the
   session before.
6. For the pre-commit hook, give each project's `checks.tsv` the row `terms`
   when it lacks one. A product that tracks `hooks/` needs `core.hooksPath` set
   to `hooks` in its clones; `jig start` sets it in the worker's product clone
   at the next start, and `jig new` sets it in the clones it makes.

Requested by: Eric.

Units: 5 minor, 1 patch, 16 none

## 0.4.1

What changed: the supervisor `jig orch` no longer types a line into a session
while someone is writing in it. Each line that it delivers from its queue now waits until the input box of the session
is empty and has not changed for 10 seconds; the box is looked at once a second
while the supervisor rests between polls. Waiting lines go in the order they
came, and a line held by typed text is logged once, not at every look. Faint or
grey text in the box, such as a placeholder or a suggested prompt, counts as
empty; text in the normal colour, a pasted-text or image mark, or a "!" shell
line counts as typed. A line the supervisor types itself counts as a change, so
the next queued line waits the quiet time again. Dialog handling, the rules for a
line that fails, `deliver` and `jig send` are unchanged.

Files and formats: changed `libexec/jig-orch` (new settings `JIG_ORCH_QUIET`,
the seconds the box must stay empty and unchanged, default 10, and
`JIG_ORCH_BOX_CHECK`, the seconds between looks, default 1) and
`lib/jig_tmux.py` (a styled screen capture and the reading of the input box). No
file format changes.

Migration: none for a project. A host moves to this version with
`jig upgrade 0.4.1` and restarts the supervisor so that the new loop runs.

Requested by: Eric.

Units: 0 minor, 1 patch, 2 none

## 0.4.0

What changed: jig releases itself and other projects. `jig release <project>
prepare` makes the release commit of the line (change log entry with its unit
counts, version bump, push), waits for green CI on that commit, proves it from a
clean clone with an offline build of the source archive, checks the release
files, runs `jig terms check`, `jig privacy scan` and every row of `checks.tsv`,
and stages the release files with `SHA256SUMS`. A rerun after a failed step
works on the same release commit. `jig release <project> publish` tags the
release in both repos, makes the GitHub release, reads it back without a login
and moves master to the line; `publish --dry-run` prints each action and changes
nothing; `verify <version>` compares the published files with the staged ones.
`jig terms check` looks for the private terms in the product, its commit
messages and built files; `jig privacy scan` looks for serials, host names,
addresses, UUIDs and MAC addresses in fixtures and captures. `jig upgrade`
downloads a release, checks it against its `SHA256SUMS` and installs it under
`/opt/jig`; `jig changelog --since <version>` prints the entries after a
version. The product gets the make targets `version-bump`, `package`,
`package-check` and `source-archive`, and `install.sh` also installs from a
package file. `jig new` gives a new product a CI workflow that runs
`make check` on every push and makes the shared checks directory; `jig run-check`
copies the exit code of a row of another account there, where prepare reads it;
`jig orch` sends the reminders of the Open items of `state.md` that come due.
`tools/ci-green --wait <seconds>` waits for the CI jobs of a commit. This is the
first version published from the new public repository, whose history starts
with one import commit.

Files and formats: new `libexec/jig-release`, `libexec/jig-terms`,
`libexec/jig-privacy`, `libexec/jig-upgrade`, `libexec/jig-changelog`,
`lib/jig_package.py`, `lib/jig_push.py`, `tools/push-on-token.sh`, `VERSION`,
`CHANGELOG.md`, `README.md`, `THIRD-PARTY-NOTICES` and `SOURCE-OFFER`. Changed:
`Makefile`, `bin/jig` (changelog and upgrade always run from current),
`tools/install.sh`, `tools/ci-green`, `lib/lint_a.py`, `libexec/jig-new`,
`libexec/jig-run-check`, `libexec/jig-orch` and the templates of `jig new`, among
them `.github/workflows/ci.yml` and the `Open` lines of `state.md` for the token
and the logins. A release is staged in `~/ws/reviews/<project>/release/<X.Y.Z>/`.

Migration: a host makes `/srv/jig/checks/<project>/` with the group `jig`, mode
2775, before the first unit that runs a row of another account. A project that
releases with jig gives its product the four make targets and a CI workflow, and
the implementer account gets the project's token file and the push URL that
`tools/push-on-token.sh` sets. A host moves to this version with
`jig upgrade 0.4.0`.

Requested by: Eric.

Units: 6 minor, 2 patch, 26 none

## 0.3.0

What changed: records and their trace. `jig trace` ties the record IDs of a
project's specs to the lines of its product: `gen` writes the trace entries,
`check` checks them against the product and the specs, `form` writes the ledger
entry of a commit, and `coverage` runs the coverage checks. `jig tag` makes an
approval tag after its checks. Lint A reads a pattern file of the product, so
that a test name carries no control ID and a test string no process ID.
`jig report` also refuses a report when a product commit made during the unit
and not named in the report touches the product's vector directory.

Files and formats: new `libexec/jig-trace`, `libexec/jig-tag`,
`lib/jig_trace.py`, `share/trace-diff.gitattributes` and
`tools/lint-a-patterns.txt`, the pattern file, with its template in `jig new`.
The `-dev` Makefile of a new project runs `jig trace check` as its check.
Changed: `lib/lint_a.py`, `lib/jig_ids.py`, `libexec/jig-report`,
`libexec/jig-orch` and the templates `CLAUDE.md`, `ORCHESTRATOR.md` and
`README.md` of `jig new`.

Migration: in the product, add `tools/lint-a-patterns.txt` from the template of
`jig new` to turn on the checks of test names and test strings; a product
without it gets neither check. In the `-dev` repo, make `make check` run
`jig trace check`, as the template does.

Requested by: Eric.

## 0.2.0

What changed: the orchestrator runs batches of units on its own. New commands
`jig batch`, `jig close`, `jig report`, `jig run-check`, `jig hold` and
`jig unhold`, `jig send`, `jig ctx` and `jig recompute`. `jig wait`, `jig cat`
and `jig validate prompt` read the clean room switch from the project profile of
the kickoff record. The client functions `jigin`, `jigblock` and `jigshot`
take the host from `JIG_HOST`. Each installed version carries the owner's
preferences, `prefs.md`.

Files and formats: new `libexec/jig-batch`, `jig-close`, `jig-close-worker`,
`jig-ctx`, `jig-hold`, `jig-unhold`, `jig-recompute`, `jig-report`,
`jig-report-worker`, `jig-run-check`, `jig-send` and `jig-send-worker`; new
`lib/jig_context.py`, `lib/jig_hosts.py`, `lib/jig_profile.py` and
`lib/jig_push.py`; new `prefs.md` and the template `impl/orch/handoff.md`.
New host file `/srv/jig/hosts.toml`, the host list. The kickoff record has a
section "Project profile". Changed: `jig new`, `jig orch`, `jig start`,
`jig validate`, `jig wait`, `jig cat`, `share/jigfn.sh`, the templates of the
prompt, the report, `CLAUDE.md`, `ORCHESTRATOR.md` and `state.md`.

Migration: write `/srv/jig/hosts.toml` with one `[[host]]` table for each
host. Add the section "Project profile" with the `clean room` switch to the
kickoff record of each project; without a value the tools act as with the clean
room on. Add `impl/orch/handoff.md` to each `-dev` repo from the template. On
the laptop, set `JIG_HOST` before the client functions are sourced. Set the
motd lines of the new tools.

Requested by: Eric.

## 0.1.0

What changed: the first version. The dispatcher `jig` and the commands
`jig new`, `jig start`, `jig status`, `jig wait`, `jig cat`, `jig orch`,
`jig run`, `jig validate` and `jig which`; lint A and the commit-msg hook;
`make check`; the CI check `ci-green`; the seeded-break runner `run-mutants`;
the install script; `push-on-token`; the client functions `jigin`, `jigblock`
and `jigshot`.

Files and formats: the tree `bin/`, `libexec/`, `lib/`, `hooks/`, `tools/`,
`share/` and `templates/`; the forms of the unit prompt and the unit report;
the project conf file `~/.config/jig/<project>.conf`; the motd lines in
`share/motd.tsv`.

Migration: none; this is the first version. Install it with
`tools/install.sh`, then link `/usr/local/bin/jig` to `/opt/jig/current/bin/jig`
and set the motd lines.

Requested by: Eric.
