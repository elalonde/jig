"""The freezes of the host that a running unit lived through, kept in a file beside its lock.

The guest that runs the accounts can be stopped for hours, and at the resume its clocks
jump forward over the stop. The unit did not run in that time, so it must not count
toward the timeout of jig wait, which is 3 times the expected minutes since the start in
the lock. jig wait sees such a jump as a step between two of its polls that is far
longer than a poll, and keeps it in the file <lock>.freeze, so that a later jig wait of
the same unit, and the supervisor of jig orch, move their limit by it too.

Each line of the file holds one freeze, as three whole numbers split by tabs, in seconds
since the epoch: the start of the lock, then the times of the two polls around the step.
A line of another start belongs to an earlier run of the unit and counts as no line.
Two waits can run on one unit at once, and each adds its own line for the same freeze,
so the length of the freezes is the length of the union of the intervals, not the sum of
their lengths.
"""

import os
import re

FIELDS = re.compile(r"([0-9]+)\t([0-9]+)\t([0-9]+)")


def freeze_path(lock):
    return lock.with_name(lock.name + ".freeze")


def start_mark(start):
    """Return the whole seconds since the epoch of a lock's start, a datetime, as the
    first field of a line names it."""
    return int(start.timestamp())


def union_length(intervals):
    """Return the length of the union of the intervals, each a pair of start and end."""
    total = 0
    reach = None
    for begin, end in sorted(intervals):
        if reach is None or begin > reach:
            total += end - begin
            reach = end
        elif end > reach:
            total += end - reach
            reach = end
    return total


def read_intervals(lock, start):
    """Return the freezes of this start of the lock, as pairs of start and end.

    A missing file holds no freeze. Return None when a line of the file does not parse,
    whichever start it names: a reader then cannot know what the file was meant to say.
    """
    try:
        with open(freeze_path(lock), encoding="utf-8") as stream:
            text = stream.read()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        return None
    mark = start_mark(start)
    intervals = []
    for line in text.splitlines():
        matched = FIELDS.fullmatch(line)
        if not matched:
            return None
        owner, begin, end = (int(field) for field in matched.groups())
        if end < begin:
            return None
        if owner == mark:
            intervals.append((begin, end))
    return intervals


def frozen_seconds(lock, start):
    """Return the seconds of this start of the lock in which the host did not run, or
    None when the file does not parse."""
    intervals = read_intervals(lock, start)
    return None if intervals is None else union_length(intervals)


def add_freeze(lock, start, begin, end):
    """Add one freeze of this start of the lock to the file.

    The line goes in one write in append mode, so that the line of another wait that
    saw the same freeze at the same time is not mixed into it. The file is
    group-writable, as the other files that jig wait keeps beside the lock are.
    """
    data = f"{start_mark(start)}\t{int(begin)}\t{int(end)}\n".encode("utf-8")
    descriptor = os.open(freeze_path(lock), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o664)
    try:
        if os.write(descriptor, data) != len(data):
            raise OSError(0, "the line was written only in part")
    finally:
        os.close(descriptor)
