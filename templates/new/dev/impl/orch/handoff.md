# @PROJECT@ orchestrator handoff

Written at each rollover, by the session that ends, for the session that the
supervisor starts next. Write it with `state.md`, commit both together, then
exit. The fresh session cites the commit of this file in its first update.

## Session

The time this session ended, and why: the soft context limit (`jig ctx`
exit 3) or the hard context limit (exit 4). No rollover yet.

## In hand

What this session was doing when it stopped: the step, the unit or brief it
concerned, and how far it got. Name each file that holds the work. A step that
is not complete is named here as not complete. While batches run, name for
each running batch its batch file, its output file, the pid of its `jig batch`
and each of its running units. Nothing yet.

## Last message to Eric

The full text of the last message that this session gave Eric, written before
the rollover. The next session restates it in full, marked as such, before its
first update. Nothing yet.

## First for the next session

The actions the next session does first, in order, before any new work. Name
a file only when the next session must read it. A jig upgrade is never an
item here: run it when a batch ends, before the next batch starts. Nothing
yet: start with the "Next units" of `state.md`.
