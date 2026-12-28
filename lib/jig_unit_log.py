"""The life of a unit as origin records it: the lines of status.log and the commits of a run.

jig start and jig close each append one line to impl/log/status.log in the
orchestrator's clone of the -dev repo, commit that file alone and push it. A line reads
"<time> <ID> start|end <status> <commit>". The status of a start line is "started"; that
of an end line is the status of the unit's report, or "dead" for a worker that was
closed without one. A status can hold a space, as "NEEDS ERIC" does, so the commit is
always the last field.

A unit can run more than once under one ID. Each start commits "status: <ID> start", and
the newest such commit on origin begins the current run. The unit's own commit
"log: <ID>" after it is the report of that run, and jig report's commit "report: <ID>"
after the report says that the report is filled.

Everything here runs in the orchestrator's account, with the standard library only.
"""

import collections
import os
import pathlib

import jig_push

STATUS_LOG = "impl/log/status.log"
STARTED = "started"
DEAD = "dead"

# The statuses that line 1 of a report can give, as the text before its colon.
OK = "OK"
STOPPED = "STOPPED"
NEEDS_ERIC = "NEEDS ERIC"
NEEDS_SPEC = "NEEDS SPEC"
REPORT_STATUSES = (OK, STOPPED, NEEDS_ERIC, NEEDS_SPEC)

# One line of status.log: kind is "start" or "end", and line is the text as the file
# holds it.
Entry = collections.namedtuple("Entry", "time unit kind status commit line")

# Why append wrote no line to origin: step is COMMIT or PUSH, and detail is the reason.
Failure = collections.namedtuple("Failure", "step detail")
COMMIT, PUSH = "commit", "push"


def start_line(time, unit, head):
    """Return the line of a start; head is the commit of origin that the start saw."""
    return f"{time} {unit} start {STARTED} {head}"


def end_line(time, unit, status, commit):
    return f"{time} {unit} end {status} {commit}"


def parse_line(line):
    """Return the Entry of a line, or None for a line with fewer than 4 fields or a third
    field that is neither start nor end."""
    fields = line.split()
    if len(fields) < 4 or fields[2] not in ("start", "end"):
        return None
    return Entry(fields[0], fields[1], fields[2], " ".join(fields[3:-1]), fields[-1], line)


def read(clone, ref):
    """Return the entries of status.log at a ref of the clone, oldest first; none when
    the ref has no such file."""
    shown = jig_push.git(clone, "show", f"{ref}:{STATUS_LOG}")
    if shown.returncode != 0:
        return []
    return [entry for entry in map(parse_line, shown.stdout.splitlines()) if entry]


def unit_entries(clone, ref, unit):
    """Return the entries of one unit in status.log at the ref, oldest first."""
    return [entry for entry in read(clone, ref) if entry.unit == unit]


def append(clone, branch, line, subject, trailer):
    """Append the line to status.log, commit the file alone and push it.

    Return None when origin has the line, or a Failure. On a failure the clone is as it
    was before: a line left in the working file would go out with the next start or
    close, as a line of a start or an end that never happened, and until then every jig
    close would refuse the uncommitted change. So when the commit fails, the file goes
    back to its old length and its index entry to that of HEAD; a failed push takes its
    commit back by itself.

    The commit alone decides. git commit --only reads the working file itself, so it
    works for a file that git knows also when the git add before it failed, for
    example while another git command held the index for that moment; that commit is
    then pushed like any other. Cutting the file back after such a commit would leave
    the clone with a commit that origin lacks and a working file without its line.
    For a file that git does not know yet, a failed git add makes the commit fail too.
    """
    log = pathlib.Path(clone) / STATUS_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    size = log.stat().st_size if log.exists() else None
    with open(log, "a", encoding="utf-8") as stream:
        stream.write(f"{line}\n")
    jig_push.git(clone, "add", "--", STATUS_LOG)
    committed = jig_push.git(clone, "commit", "-q", "-m", f"{subject}\n\n{trailer}",
                             "--only", "--", STATUS_LOG)
    if committed.returncode != 0:
        if size is None:
            log.unlink(missing_ok=True)
        else:
            os.truncate(log, size)
        detail = f"cannot commit {STATUS_LOG}: {jig_push.last_line(committed)}"
        # The index can still be held by the command that made the commit fail; then
        # the staged line stays in the index, and the caller must say so.
        reset = jig_push.git(clone, "reset", "-q", "--", STATUS_LOG)
        if reset.returncode != 0:
            detail += (f"; and its index entry still holds the line: "
                       f"{jig_push.last_line(reset)}")
        return Failure(COMMIT, detail)
    detail = jig_push.push_commit(clone, branch)
    return Failure(PUSH, detail) if detail else None


def newest_commit(clone, revisions, subject):
    """Return the newest commit in revisions whose subject is exactly subject, or None."""
    listed = jig_push.git(clone, "log", "--fixed-strings", f"--grep={subject}",
                          "--format=%H %s", revisions)
    for line in listed.stdout.splitlines():
        commit, _, text = line.partition(" ")
        if text == subject:
            return commit
    return None


def run_of(clone, ref, unit):
    """Return the newest start commit of the unit at the ref and the report commit of
    that run, each None when there is none.

    A report commit of an earlier run comes before the newest start, so it does not
    count.
    """
    started = newest_commit(clone, ref, f"status: {unit} start")
    if started is None:
        return None, None
    return started, newest_commit(clone, f"{started}..{ref}", f"log: {unit}")


def filled(clone, ref, unit, logged):
    """Return the commit "report: <ID>" after the report commit logged, or None."""
    return newest_commit(clone, f"{logged}..{ref}", f"report: {unit}")


def closed_ok(clone, ref, unit):
    """Say whether the ref shows the unit closed with the status OK and a filled report.

    The newest line of the unit must be an end line with the status OK, and a commit
    "report: <ID>" must come after the newest "log: <ID>".
    """
    entries = unit_entries(clone, ref, unit)
    if not entries or entries[-1].kind != "end" or entries[-1].status != OK:
        return False
    logged = newest_commit(clone, ref, f"log: {unit}")
    return logged is not None and filled(clone, ref, unit, logged) is not None


def reported_runs(clone, ref, units):
    """Return the units, among these, whose newest commit of a start or a report at the
    ref is a report commit.

    One walk of the subjects, newest first, serves every unit, which is why a poll of
    several units uses this and not run_of. A unit with a report commit and no start
    commit counts as reported.
    """
    listed = jig_push.git(clone, "log", "--format=%s", ref, "--")
    subjects = listed.stdout.splitlines() if listed.returncode == 0 else []
    reported, seen = set(), set()
    for subject in subjects:
        for unit in units:
            if unit in seen:
                continue
            if subject == f"log: {unit}":
                reported.add(unit)
                seen.add(unit)
            elif subject == f"status: {unit} start":
                seen.add(unit)
    return reported


def status_word(first_line):
    """Return the status of a report from its first line: the text before the first
    colon, or the whole line when it has no colon."""
    return first_line.split(":", 1)[0].strip()
