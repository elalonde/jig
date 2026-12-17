# jig

jig is a command-line tool for software projects in which agents write the
specification and the code, and a person may select from different tiers of
personal involvement. An agent is a program that uses a language model to read
files, run commands and write code. One run of the agent is called a session.

An agent can build a large program over many sessions, but each session starts
with no memory of the one before.

One interesting use of jig is to build a clean room implementation: the system
builds code written from a specification by an agent who never saw the original
source. The specification might be from existing source material, a corpus of
documentation, or simply a conversation with the user.

However, jig does not require a strict clean room separation of roles. Projects
are defined during a kickoff, and they may be configured with a much tighter
integration between spec writer, orchestrator, and implementer. This approach is
useful when speed is the primary goal. In this scenario, all workers are
permitted to view each other's work directly and answer any questions. The work
is still separated by role to support an increase in concurrency (it is possible
to work on the spec of the next unit while the current unit is in process).

jig divides the work among three roles, and each role has its own Unix account,
using ownership permissions to ensure separation of concerns. The orchestrator
plans the work and writes the prompts. The spec writer writes the specification,
and the implementer writes the code.

Each project has two git repositories. The product repository contains the
actual code, comments and documentation, written with humans in mind; in it, we
avoid obfuscated code and agent-style comments that are useless and irritating
to the human observer. The sidecar repository, following the naming convention
`<project>-dev`, is where all of the agent comments, reports, and contextual
information are stored (i.e. slop).

The user answers the questions that he or she has ruled the orchestrator may
not decide, and may choose to manually approve each minor or major release.
Between these points the sessions work unattended.

jig is useful as a build system, serving as the system of record for agent-style
software development. Its use of specifications and detailed records helps
ensure that there is always sufficient context to resume work. Its explicit
separation of agent records from the product minimizes the toil of human
programmers as we work alongside our clanker friends.

## The three roles

There are three main roles in jig. The limitations of a given role are decided
during kickoff. Some are enforced by a prompt that the orchestrator implants
into worker sessions. Others are programmatically encoded into the system by the
orchestrator, such as file permissions and network access.

### The orchestrator

The orchestrator is the session that the user talks to. It writes the prompt of
every unit, decides which units run next, and deals with the questions that come
back from the implementer or spec writer. It keeps its notes in the sidecar
repository, so a new orchestrator session can take over from an old one. By
convention, the orchestrator runs in a persistent tmux session, so the user
always has a consistent path to the most recent orchestrator session.

The orchestrator records acceptance of performed work through git tags. This is
how development progress marches forward. If the clean room option is selected,
the process and the handoffs between the three roles are much stricter. Also,
the human must tag the session work manually to denote acceptance.

### The spec writer

The spec writer produces the specification in its own words. It works from
existing source material, a corpus of documentation, or a conversation between
the user and the orchestrator. The conversation reaches the spec writer through
the kickoff record, the document that starts each project.

The spec writer also writes the plan of units, and makes the test vectors. These
are files of known inputs and outputs that the product's tests read. The
implementer later uses these vectors to build tests. In this way, the tests are
always built against the specification.

With clean room mode enabled, it may not write product code, because it has read
the original. In this case, the only part of the product repository that it
changes is the directory of test vectors.

### The implementer

The implementer writes the product code, its tests and its tools. It reads the
approved specification and the product repository. With the clean room off, it
may also read public documentation and the work of the other two roles.

It may not read the original material or change a test vector. If it could
change a vector, it could make a failing test pass without fixing the code.
Where the specification is silent, it may not decide how the product behaves,
because the user approved the specification and would not see that decision.

## The life of a project

`jig new <project>` creates the directories and the settings, and makes the
first commit in both repositories. The steps that need the user's GitHub login
go into a script, which the user runs.

### Kickoff

The user and the orchestrator work out the kickoff record,
`specs/00-kickoff.md` in the sidecar repository. It states the project's
purpose, what counts as done, the phases, the release policy, and which sources
nobody may use. It also holds switches, such as `clean room: on`. The user
approves the record with `jig tag`, which makes a tag such as `kickoff-r1` and
pushes it.

### Specification

Specifications for code to be written are authored by an agent running under the
spec writer account. Before they are put into action, they are reviewed by the
highest-available model family. The findings that block approval are called
must-fix findings. One unit of the spec writer fixes them, and no second review
follows. The other findings go to a backlog.

Once the specification passes review, it is approved with a tag such as
`spec-p1` and queued for work. With a clean room enabled, the user gives this
approval and makes the tag. Without a clean room, the higher-family model review
is sufficient, and the orchestrator makes the tag.

### Plan and batches

With an approved specification, the spec writer then generates the
implementation plan, which lists the order and content of the units of work to
be done, and calls out the dependencies of each. The orchestrator groups them
into batches. A batch is a logical grouping of unit work, collected in such a
way as to balance the need for sufficient context to complete the work and the
need for efficient token consumption. This balancing act is self-improving
through periodic review of batches, units, and token utilization over time. All
of this is automated into the jig design.

`jig batch` starts a unit when every unit that it depends on has reported
success. It runs one unit at a time in each account. It starts nothing new when
a unit reports that it needs the user, ends without a valid report, waits at a
dialog that nobody answers, or runs for three times its expected time.

### Implementation

The implementer works through the units of the plan, with one fresh session for
each unit. The orchestrator or `jig batch` starts a unit with a command like
this:

    jig start demo impl a1 ~/ws/prompts/demo/a1.md --expected 60

`a1` is the ID of the unit, and 60 is the expected time in minutes. Among other
things, `jig start` refuses a prompt in the wrong form, a specification tag that
is not on origin, a sidecar clone with uncommitted changes, and an account where
another unit of the project runs. When all its checks pass, it starts the agent
in tmux with the prompt as the first message.

The prompt says what to read and what not to read, what the unit may change,
what it has to achieve, and how to prove the result.

The prompt also assumes that something in the product is missing or wrong, for
example that a command does not exist yet, or that a certain input makes it
fail. The unit tests this assumption before it changes anything. It takes a
measurement that the prompt names, such as running the command with that input,
and compares the result with the one that the prompt expects. This is the
premise check. If the command already exists, or the input does not make it
fail, there is nothing to change. The unit then reports that and leaves the
product alone.

With the existence of a problem verified, the session then reads the parts of
the approved specification that the prompt names, and writes the code and its
tests. Each rule of the specification has an ID. Comments in the product leave
the IDs out, so that humans are not swamped with internal detail of agent-driven
development. Instead, the IDs go into the ledger within the sidecar repository.
The model of the ledger is one file for each product commit. Each file lists the
functions that the commit changed and the rules behind the change. This enables
agents to (perhaps much later) reconstruct the necessary context to understand
the current state of the product.

#### Checks and the report

`checks.tsv` in the sidecar repository lists the checks of the project, each
with its command and time limit. The session runs a check with
`jig run-check <project> <name>`, which records the exit code in a file.
`jig report` later copies the exit code into the report, but does not replace a
result that the session wrote itself.

The first line of the report is the status:

- `OK`: every step of the prompt is done.
- `STOPPED`: the session ended early, and steps are left.
- `NEEDS SPEC`: a gap in the specification blocks the unit.
- `NEEDS ERIC`: the user has to act. The name Eric is fixed in the code.

#### Questions

When an implementer finds a case that the specification does not cover, it
writes a question in `QUESTIONS.md` in the sidecar repository, with the options
and its recommendation. If the question blocks the unit, the session commits the
work that is complete and reports `NEEDS SPEC`. `jig batch` then holds back the
units that depend on it and runs the others.

If the specification or public documentation already has the answer, the
orchestrator points to it. If a detail is missing, a unit of the spec writer
adds it. If the answer would change the scope of the project, or make the
product behave differently from the original, the user decides. The spec writer
puts its own questions in the same file.

Without a clean room, any of the three roles may answer a question directly. The
user still decides a question that would change the scope.

#### Long units

The work of a session gets worse as its context fills, so jig sets limits. After
each step the session updates a progress file and runs `jig ctx`, which prints
the size of its context. The session is told to start no new step after reaching
a token limit set by the user (e.g. 200,000) and a subsequent hard limit will
stop all work after the next commit. `jig batch` then starts the same prompt in
a fresh session, which reads the progress file and continues from the next step.

### Phase Gates

For very large projects, the kickoff may define phases of the project. A phase
is a large body of work that subsequent areas of the product later depend on
(for example, a protocol model, network library, or client API). When a phase is
complete, a series of verifications are performed against the code. This starts
with a code review, but also includes fuzzing, interactive functional tests,
valgrind reports, and other verification processes. Any quality issues are
collected into a final unit to resolve must-fix findings.

### Release

An implementer unit runs `jig release <project> prepare`. This command commits
the change log entry and the new version, waits for CI on that commit, and
builds and tests it in a fresh clone. It searches for any personal, private, or
restricted information (e.g. labels or hostnames) that agents might have leaked
into the product or sidecar repository. A failure stops the release and is
reported to the user. If the failure is a false positive, the user may continue
the release.

`jig release <project> publish` tags the commit, creates the GitHub release,
compares its files with the ones that were built, and moves `master` to the
release commit. `jig release <project> verify <version>` then checks the
published files, the tag, and the result of CI on `master`.

## Reference

### What is in the tree

- `bin/jig`: the command on the path. It runs the version of jig that the
  project is pinned to, or the newest installed version if there is no pin.
  `jig changelog` and `jig upgrade` always run from the newest one.
- `libexec/jig-<name>`: the subcommands. `jig` with no arguments lists them, and
  the text at the top of most of these files describes the command in full.
- `lib/`: the Python modules that the subcommands share.
- `tools/`: the install script, the comment lint, the test runner, the check of
  CI results, a script that makes a clone push with a GitHub token, and
  `run-mutants`. The last one breaks each tool of jig with a patch, and fails if
  the tests still pass. The patches are in jig's own sidecar repository.
- `tests/`: the test suite that `make check` runs.
- `hooks/`: `commit-msg` checks the messages of jig's own commits. `pre-commit`
  is the term check, which `jig new` and `jig start` install in product clones.
- `templates/`: the files that `jig new` writes into a project, and the forms of
  a prompt and a report.
- `share/`: shell functions for the user's own machine, and the git attributes
  that `jig trace form` uses.
- `prefs.md`: the user's preferences for messages from the orchestrator.
- `CHANGELOG.md`: one entry for each version, newest first.

### Requirements

jig needs Debian 13 or a similar system with bash, git, Python 3.11 or newer,
tmux, OpenSSH, and the agent program that `THIRD-PARTY-NOTICES` names. It uses
only the Python standard library. `make check` also needs shellcheck, and the
setup script that `jig new` writes needs the GitHub command `gh`. Both
repositories of a project are on GitHub.

Before you run `jig new`, create the three accounts, let the orchestrator reach
the other two by ssh, and make `/srv/jig` and `/run/jig` writable for all three.
All projects on the host share these accounts. `jig new` reads the facts of the
host from `/srv/jig/host.conf`, and `templates/new/README.md` lists the keys.
With `--existing`, `jig new` adds a sidecar repository to a product already on
GitHub.

### Build and test

    make            # the same as make check
    make check      # dependencies, commit-msg hook, tests, shellcheck, comment lint

`make check` also runs in an unpacked source archive with no network access.
There it installs no hook, and the comment lint checks only its general patterns
because the list of private terms is not in the archive.

In a clone, the comment lint reads that list from the private sidecar clone
`../jig-dev`, and fails without it. If you do not have the sidecar clone, run
`CI=true make check`. The comment lint then checks only its general patterns.

In a clone, `make check` also sets the hooks path to `hooks/`. The `pre-commit`
hook there refuses every commit when `../jig-dev` is missing. To commit in a
clone of your own, run `git config --unset core.hooksPath` after `make check`.

### Release files

    make version-bump VERSION=<X.Y.Z>   # write the version into VERSION
    make package                        # dist/jig-<X.Y.Z>.tar.gz
    make package-check                  # check the package
    make source-archive                 # dist/jig-<X.Y.Z>-src.tar.gz

The package and the source archive hold the same files. Both take the version
from the committed `VERSION` file, so commit the version bump first.

### Install and upgrade

    tools/install.sh <clone or package file> /opt/jig <X.Y.Z>

This installs one version under `/opt/jig/<X.Y.Z>/` and points
`/opt/jig/current` to the newest one. An installed version never changes. A
second install of the same content does nothing, and different content under the
same version is refused.

`jig upgrade <X.Y.Z>`, run as the account that owns `/opt/jig`, downloads that
release from GitHub, checks its files against `SHA256SUMS` and installs it. Set
`JIG_UPGRADE_REPO=<owner>/<repo>` to name the GitHub repository of jig, unless
the account has jig's own two clones in `~/ws/src`.

`jig upgrade <project> <X.Y.Z>` also pins the project to that version in each
of its accounts, and refuses while a unit of the project runs.
`jig changelog --since <X.Y.Z>` prints the entries after a version.

`jig branch <project> <X.Y>`, run as the orchestrator, moves a project to
another version line, which is a branch such as `0.2`, in all of its accounts.
It leaves a clone with unfinished work as it is and names it, and it refuses
while a unit or a batch runs.

### License

MIT, in `LICENSE`. `THIRD-PARTY-NOTICES` lists the programs of others that jig
runs, and `SOURCE-OFFER` says where to get the source of each release.
