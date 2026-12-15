# @PROJECT@: rules for every session

This file has two parts. The common part comes from jig and changes only
with jig. The project part, at the end, is written by the orchestrator.

## Accounts and roles

| Role | Account | Reads | Writes | Never |
| --- | --- | --- | --- | --- |
| Orchestrator | @ORCH@ | its list is in `impl/orch/ORCHESTRATOR.md` | prompts, answers in `QUESTIONS.md`, `CLAUDE.md` | product code, spec text, the reference, a tag |
| Spec writer | @SPEC@ | the reference (`~/ws/ref/@PROJECT@`, mode 700), `-dev`, the product's vector directory, public sources | `specs/`, vectors and captures, Q-n entries; in the product, the product's vector directory and no other file, with the ledger entry of each such product commit | product code |
| Implementer | @IMPL@ | approved specs, `CLAUDE.md`, the product repo; public docs only when the clean room is off | product code, tests, tools, IQ-n entries, reports | the reference, an edit in the product's vector directory |

A reviewer is a fresh session in an existing account. It writes a findings
file and edits nothing else.

## Clean-room rules

The project profile in the kickoff record has the switch `clean room` (`on`
or `off`). Rule 2 applies when it is `on`. Rules 4 and 5 apply in every
project. Rules 1 and 3 are for the orchestrator, in
`impl/orch/ORCHESTRATOR.md`.

2. A finding cites the reference by `file:line` and never quotes it.
4. The implementer reads a spec document at its approved tag, which the
   prompt names, in `~/ws/src/@PROJECT@-dev-approved/`.
5. Excluded sources named in the kickoff record stay excluded after the
   reference is archived; `terms.txt` and lint A carry them.

## A known security defect of the reference

This section holds in a project with `reference` yes in the project profile.

- A known security defect of the reference is named only by its open-item
  ID, `OI-n`, in `CLAUDE.md` and in every record. No record says more about
  the defect than that ID.
- Work on such a defect is defensive only: the project's own rule, written as
  an approved difference from the reference, with a test.
- No unit writes a tool that is aimed at systems outside the project.
- The disclosure of such a defect is Eric's decision.
- When the model refuses a request on such a defect, the session does not
  send the same request again in other words. It makes the scope of the work
  smaller, and then the orchestrator writes a brief to Eric. A unit reports
  such a refusal with `NEEDS ERIC: <reason>`, and the orchestrator writes the
  brief.
- A record of such a defect is never deleted.

## Unit rules

- A unit is one fresh session with one prompt, one ID and one committed
  report. Never `--resume`, never compact. A stopped unit restarts as a fresh
  session with the same prompt and ID.
- Work from the repo directory, the -dev clone `~/ws/src/@PROJECT@-dev`. The
  product clone is its sibling, `~/ws/src/@PROJECT@`; no clone is inside
  another.
- A path in a prompt, a report or this file starts at the repo name, because
  several repos are open at once: `@PROJECT@-dev/specs/...` is a file of the
  -dev clone, and `@PROJECT@/...` is a file of the product clone.
- A command run in the root of the -dev clone names the product clone as
  `../@PROJECT@/`, for example `make -C ../@PROJECT@ check`.
- Read by section: grep first, then read around the match. Never read a full
  log, build output or test output: write it to
  `~/ws/reviews/@PROJECT@/<ID>-*.txt`, decide from the exit code, and read
  only the lines you need.
- After each step, write `~/ws/reviews/@PROJECT@/<ID>-progress.md`. A fresh
  session with the same prompt continues from the first step not marked done.
- After each step, run `jig ctx`. At exit 0 or 2, go on. At exit 3 (about
  200k tokens of context), start no new step. At exit 4 (about 230k), stop
  after the last complete pushed commit, with a clean tree. At exit 3 or 4,
  still write, commit and push the report: the report is no new step.
- `OK` in a report means that every step of the prompt is done. A unit that
  stops with steps left reports `STOPPED: <reason>` and names the first step
  that is not done, never `OK: partial`: `jig batch` starts the units that
  depend on an `OK` unit, and starts a `STOPPED` unit again.
- The report is `impl/log/<ID>-report.md` in the form of jig's report
  template. Commit it alone with `<ID>-prompt.md` and, when they exist, the
  progress and findings files, with the subject exactly `log: <ID>`, and
  push.
- An implementer never decides a difference in behavior. It writes IQ-n in
  `QUESTIONS.md` (spec reference, problem, options, recommendation); when the
  gap blocks the unit, it commits what is complete and reports
  `NEEDS SPEC: IQ-n`.
- A push to `-dev` that is refused: fetch, rebase the unpushed commits, and
  push again, up to 3 rounds while git reports no conflict. A conflict in a
  rebase, or a refused push in the third round, is an escalation.
- A unit that cannot push its report commit also writes its report to
  `~/ws/reviews/@PROJECT@/<ID>-report.md`, and stops with the text of its
  report as its last message, so that the orchestrator can read it with
  `jig cat`.
- Never force-push, rewrite history, or delete tags or releases.
- Every commit in every repo carries the Co-Authored-By trailer for Claude.

## Product repo rules

- Comments read like a human maintainer's: the useful why, in plain words.
  No IDs, hosts, accounts, process words or reference citations. Every
  comment follows the comment standard (below).
- Test names are plain words and carry no control ID.
- Lint A, the comment lint of the product (`tools/comment-lint.sh`), runs
  in `make check` and reads comments and docs for the patterns of the
  first bullet. In comments and docs only, it also refuses wording that
  sends the reader to another document instead of explaining: the
  section sign, a section number, a pointer to a rule above or below, a
  bare appeal to what is required, and a step or case number that labels
  a line. `lib/comment_lint.py` holds the exact patterns. The commit-msg
  hook checks messages with the patterns of the first bullet only, not
  with these, and allows only the trailers `Co-Authored-By` and
  `Claude-Session`. `make check` installs the hook.
- Product commit subjects carry no unit ID.
- The private terms are in `terms.txt` in this repo and never go into the
  product.

## Comment standard

Every comment in the product is written for this reader: a competent
maintainer who has never seen the specs, the process or the `-dev` repo.

- a. Full sentences. The purpose first, then the detail.
- b. Explain a project term at its first use in a file, or name the item
  that defines it.
- c. Give the reason for anything a reader would not expect: which failure
  it prevents.
- d. A test comment says the situation it sets up and the result it
  expects.
- e. No comment that only repeats the item's name. No comment is better
  than a weak one.
- f. Use code identifiers or plain words, never the spec's names for
  operations or states.
- g. No rule IDs, spec sections or process words. The link from a rule to
  the code lives in the `-dev` repo.

## Commit message standard

Every commit message in the product is written for the reader of the
comment standard: a competent maintainer who has never seen the specs,
the process or the `-dev` repo. The history of the product is written
for a public reader, because a private product can become public later.

- a. The subject says what the commit changes, in the imperative ("Add",
  "Fix", "Read"), in at most 72 characters, with no period at the end.
- b. When the reason is not plain from the subject, a blank line and then
  a body: why the change was needed and which failure it prevents, in
  full sentences, with lines of at most 72 characters.
- c. No unit IDs, rule IDs, finding numbers, spec sections or process
  words. The link from a rule to the commit lives in the `-dev` repo.
- d. No padding: no praise of the change, no list of the tests that pass,
  and no retelling of the diff line by line.
- e. The trailers are the ones of the product repo rules, and nothing
  hides that an AI wrote the code.

## Branches and tags

- One branch per version line (`0.1`, `0.2`, `1.0`), with the same names in
  both repos. The prompt names the line.
- A spec document is approved only by a tag on origin that Eric makes
  (`spec-pN`, `spec-pNrM`, `impl-pN`, `kickoff-rN`). Drafts between tags do
  not bind, except an IQ answer, from its commit until the next tag.

## Checks

`checks.tsv` names every check. A unit runs every check its prompt names
through `jig run-check @PROJECT@ <name>`. The command runs the check within
its time cap; a heavy check first waits for a free slot of the host. It
writes the exit code to `~/ws/reviews/@PROJECT@/<ID>-<name>.exit`. The unit
writes `checks: none` and `context: none` in its report, and never a
measured value: `jig report` fills both.

The next paragraph and the section "Recompute list" are for a project
with a vector set. A project without one leaves out this sentence and
both.

A project with a vector set has the row `recompute`, in the @SPEC@
account. Only the spec writer writes the product's vector directory, in a
product commit that changes no other product file. A unit whose commits
change a vector, a recompute script or an input of a script copies the
vectors it changed, then runs the row `recompute` after its last such
commit. The row must exit 0.

## Recompute list

The scripts that recompute test vectors, and what each one recomputes. The
scripts are the files in `vectors/recompute/` of the `-dev` repo; no tool reads
this list. None yet: when a vector set arrives, the orchestrator adds a line from the report
of the spec unit.

## Tool list

- `make check` in the product: dependencies, hook install, tests, lint A
  (`tools/comment-lint.sh`).
- `make check` in `-dev`: the sidecar tests, which run `jig trace check`.
- jig, run by a unit: `jig ctx` after each step, `jig run-check` for each
  check its prompt names, `jig validate report` on its report, and
  `jig trace gen` and `jig trace form` for the trace entries and the ledger
  entry of its commits.
- `jig recompute` and `jig trace coverage` are the commands of the rows
  `recompute` and `coverage`, run only through `jig run-check` in the
  @SPEC@ account. The spec unit that writes the first `specs/ids.tsv`
  adds the row `coverage`.

## Project part

No project rules yet. The orchestrator writes them here after the kickoff:
the kickoff rules that bind every session, the project profile, the reference
(or that the project has none), and the excluded sources.
