"""Record the state of a unit's session in a one-line file, from Claude Code hooks.

jig wait learns whether a unit works, waits for its model, has ended its turn or
shows a dialog from one small file, instead of comparing screens. Claude Code runs
this file as a hook command at the events below, with one word that says which
line to write:

    python3 -I /opt/jig/current/lib/jig_unit_state.py tool | model | idle | dialog

The word tool writes "busy <tool name> <time>", or "dialog <time>" when the tool
is the one by which the session asks the user a question; model writes
"busy model <time>"; idle writes "idle <time>", or "busy background <time>" when
the turn ended normally while a background task of the session runs, as the
function waits_for_task tells; dialog writes "dialog <time>".
The word guard, at the end of a turn, writes nothing: in an orchestrator session
that jig orch started, it refuses once the end of a turn while no event watcher of
the session runs, as the function guard tells.
The time has the form of date -Iseconds. The file holds a state word, a tool name
and a time, and never text of the session. The word tool also writes, once in
each start of the session, the time of its first tool call to a second file
beside the state file, so that jig wait can tell the processes that started with
the session from those that a tool call started.

The path of the file comes from the environment variable JIG_UNIT_STATE, which
jig start gives to the Claude Code process of the units it starts; a hook
process inherits it. Without it the command writes nothing, so the same hooks
do nothing in any other session of the account. The command prints nothing and
exits 0 even when it cannot write, because a hook that fails at the start of a
tool call can block that call, in every session of the account.

The same file holds what jig needs to write these hooks into the Claude Code
settings of an account, and to check that they are there. jig start and jig
upgrade send its text to other accounts, which hold no copy of jig's tree, so
it uses the standard library only.
"""

import datetime
import json
import os
import pathlib
import shlex
import sys
import tempfile

# The environment variable that names the state file of the unit.
STATE_VARIABLE = "JIG_UNIT_STATE"
# The tool by which a session asks the user a question: a dialog like a permission one.
QUESTION_TOOL = "AskUserQuestion"
# The state file's name ends in STATE_SUFFIX; the file beside it, with this end
# replaced by FIRST_TOOL_SUFFIX, holds the time of the first tool call of the
# session's start, in the form of date -Iseconds.
STATE_SUFFIX = "-state"
FIRST_TOOL_SUFFIX = "-first-tool"
# The hook command names the installed jig through current, as the status line
# does, because one settings file serves every project of the account.
#
# Keep this path, the table HOOKS and the lines of state_line in their present
# form. The hooks run the newest installed jig, while each project's jig wait and
# jig start run the version that the project pins. So every older installed jig
# reads what this file writes as soon as an upgrade moves current, also in the
# middle of a unit of a project that has not upgraded yet. A changed form makes
# those jig wait runs fail to parse the state file, and each of them ends its
# wait with a fault of the state file. A file that is no longer at this path is
# worse: the hook command itself fails, and a failed hook at the start of a tool
# call blocks that call in every session of the account.
COMMAND = "python3 -I /opt/jig/current/lib/jig_unit_state.py"
# An entry of the settings whose command names this file belongs to jig.
MARK = "jig_unit_state.py"
TIMEOUT_SECONDS = 10
# Each Claude Code event jig hooks, the matcher of its entry, and the word it runs
# with. Tool events take the matcher "*" for every tool; the others take none.
# Every older installed jig reads the lines these events write as soon as an
# upgrade moves current, and its jig start checks the settings for these words;
# a changed word makes those jig wait runs fail to parse the state file, and an
# older jig start refuses a unit for hooks it cannot find.
HOOKS = (
    ("PreToolUse", "*", "tool"),
    ("PostToolUse", "*", "model"),
    ("PostToolUseFailure", "*", "model"),
    ("UserPromptSubmit", None, "model"),
    ("Stop", None, "idle"),
    ("StopFailure", None, "idle"),
    ("PermissionRequest", "*", "dialog"),
)
WORDS = ("tool", "model", "idle", "dialog")

# The end-of-turn hook of an orchestrator session: it writes no state file, and it is
# written beside the table above but not checked by jig start, which needs only the
# hooks that jig wait reads.
GUARD_WORD = "guard"
GUARD_HOOK = ("Stop", None, GUARD_WORD)
# jig orch gives this variable, with the project's name, to the Claude Code process of
# each orchestrator session it starts. Every other session of the account lacks it, so
# the guard passes there.
PROJECT_VARIABLE = "JIG_ORCH_PROJECT"
# Exit 2 of a Stop hook keeps the turn going and hands its stderr to the model.
REFUSE = 2


class SettingsError(Exception):
    """The settings file cannot be read or does not have the shape Claude Code reads."""


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def tool_name(hook_input):
    """Return the tool name of a hook input, with any white space taken out.

    An input with no readable name gives "unknown": the call still starts, so the
    unit is still busy, and the line keeps its form.
    """
    try:
        name = json.loads(hook_input).get("tool_name")
    except (ValueError, AttributeError):
        name = None
    name = "".join(name.split()) if isinstance(name, str) else ""
    return name or "unknown"


def waits_for_task(hook_input):
    """Say whether a turn ended normally while a background task of the session runs.

    A session that starts a helper agent or a shell command in the background and
    waits for it ends its turn, and normally gets a new turn when the task ends. A
    helper agent is no process below the session, so with an idle line jig wait would
    take such a unit for one that stopped, and jig batch would start no further unit.
    Any type of task counts, because a unit can wait for each of them. A turn that
    ended at an API error (StopFailure) does not count: the unit stopped in the middle
    of its work, and an idle line lets jig wait report that soon.

    Every input that does not plainly name a running task gives False and none raises.
    An error here would leave the old line in the file, most often a busy one, and jig
    wait would then see a stopped unit only at its timeout.
    """
    try:
        data = json.loads(hook_input)
    except (ValueError, RecursionError):  # RecursionError: lists nested too deep to read
        return False
    if not isinstance(data, dict) or data.get("hook_event_name") != "Stop":
        return False
    tasks = data.get("background_tasks")
    return isinstance(tasks, list) and any(
        isinstance(task, dict) and task.get("status") == "running" for task in tasks)


def state_line(word, hook_input, time):
    """Return the line that a hook word writes, or None for a word that is not jig's."""
    # Every older installed jig reads these lines as soon as an upgrade moves
    # current, and its jig wait accepts only these words, each with this number of
    # fields. A new word or one more field makes those jig wait runs fail to parse
    # the state file, at every unit of a project that has not upgraded yet.
    if word == "tool":
        name = tool_name(hook_input)
        return f"dialog {time}" if name == QUESTION_TOOL else f"busy {name} {time}"
    if word == "model":
        return f"busy model {time}"
    if word == "idle" and waits_for_task(hook_input):
        # The word background stands in the place of a tool name, as model does, so an
        # older jig wait reads this line as busy too.
        return f"busy background {time}"
    if word in ("idle", "dialog"):
        return f"{word} {time}"
    return None


def write_state(path, line):
    """Replace the state file with one line, by a rename, so a reader never sees half."""
    path = pathlib.Path(path)
    descriptor, scratch = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(line + "\n")
        os.chmod(scratch, 0o644)
        os.replace(scratch, path)
    except BaseException:
        os.unlink(scratch)
        raise


def first_tool_path(path):
    """Return the first-tool file beside a state file, or None when the state file's
    name does not end in -state, so that no other file of the account is written."""
    path = pathlib.Path(path)
    if not path.name.endswith(STATE_SUFFIX) or path.name == STATE_SUFFIX:
        return None
    return path.with_name(path.name[:-len(STATE_SUFFIX)] + FIRST_TOOL_SUFFIX)


def write_first_tool(path, time):
    """Write the time of the first tool call of this start, once.

    jig wait leaves out the processes that Claude Code started before this time, such
    as a local tool server that lives as long as the session, because they are no work
    of a tool call. A later call must not move the time forward, or a background
    command that an earlier call started would count as one of those processes, and
    jig wait could end while that command still runs. jig start removes the file at
    each start, so the time is always one of this start.
    """
    first = first_tool_path(path)
    if first is None or first.exists():
        return
    write_state(first, time)


def run_hook(word, stdin):
    """Write the state line of one hook event; never raise and never print."""
    try:
        hook_input = stdin.read()
    except (OSError, ValueError):
        hook_input = ""
    path = os.environ.get(STATE_VARIABLE)
    if not path:
        return
    time = now()
    line = state_line(word, hook_input, time)
    if line is None:
        return
    try:
        if word == "tool":
            write_first_tool(path, time)
    except Exception:  # noqa: BLE001 - a hook that fails could block the tool call
        pass
    try:
        write_state(path, line)
    except Exception:  # noqa: BLE001 - a hook that fails could block the tool call
        pass


def watcher_follows(words, start, project):
    """Say whether the words after position start are those of the event watcher."""
    return words[start + 1:start + 5] == ["orch", project, "events", "--next"]


def task_is_watcher(task, project):
    """Say whether a background task of the hook input runs the event watcher of the
    project: jig, or a path that ends in /jig, then orch <project> events --next.
    Words before it, such as variables set for the command, do not matter."""
    command = task.get("command") if isinstance(task, dict) else None
    if not isinstance(command, str):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return any((word == "jig" or word.endswith("/jig")) and watcher_follows(words, index,
                                                                          project)
               for index, word in enumerate(words))


def process_is_watcher(arguments, project):
    """Say whether the arguments of a process are those of the event watcher: the
    jig-orch script, then <project> events --next."""
    return any(word.endswith("jig-orch") and arguments[index + 1:index + 4]
               == [project, "events", "--next"] for index, word in enumerate(arguments))


def read_processes(proc="/proc"):
    """Return {pid: (parent pid, arguments)} for each process of this account.

    A process that ends while it is read is left out.
    """
    uid = os.getuid()
    table = {}
    try:
        names = os.listdir(proc)
    except OSError:
        return table
    for name in names:
        if not name.isdigit():
            continue
        folder = os.path.join(proc, name)
        try:
            if os.stat(folder).st_uid != uid:
                continue
            with open(os.path.join(folder, "stat"), encoding="utf-8") as stream:
                stat = stream.read()
            with open(os.path.join(folder, "cmdline"), "rb") as stream:
                raw = stream.read()
            # The name in brackets can hold blanks and brackets, so the fields after
            # it are counted from the last closing bracket.
            parent = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        table[int(name)] = (parent, [os.fsdecode(part) for part in raw.split(b"\0")[:-1]])
    return table


def descends(pid, root, table):
    """Say whether the process pid is root or lies below it."""
    seen = set()
    while pid and pid not in seen:
        if pid == root:
            return True
        seen.add(pid)
        pid = table.get(pid, (0, []))[0]
    return False


def watcher_below(root, project, table):
    """Say whether an event watcher of the project runs at or below the process root."""
    return any(process_is_watcher(arguments, project) and descends(pid, root, table)
               for pid, (_parent, arguments) in table.items())


def session_ancestor(pid, session_id, table):
    """Return the nearest ancestor of pid that runs Claude Code with --session-id and
    this ID, or None."""
    seen = set()
    pid = table.get(pid, (0, []))[0]
    while pid and pid not in seen:
        seen.add(pid)
        arguments = table.get(pid, (0, []))[1]
        if any(word == "--session-id" and following == session_id
               for word, following in zip(arguments, arguments[1:])):
            return pid
        pid = table.get(pid, (0, []))[0]
    return None


def guard(hook_input, environ, pid=None, proc="/proc"):
    """Decide the end of a turn of an orchestrator session; return the exit code and
    the line for the model.

    The session waits for its event watcher, a background command whose end gives it
    its next turn. A turn that ends with no watcher running leaves a session that no
    event can wake, so the end is refused once and the model is told to start it. The
    background tasks of the hook input are the first test; with no such list, the
    processes below this session's Claude Code are. Every doubt passes.
    """
    project = environ.get(PROJECT_VARIABLE)
    if not project:
        return 0, None
    try:
        data = json.loads(hook_input)
    except ValueError:
        return 0, None
    if not isinstance(data, dict) or data.get("stop_hook_active") is True:
        return 0, None
    tasks = data.get("background_tasks")
    if isinstance(tasks, list):
        found = any(task_is_watcher(task, project) for task in tasks)
    else:
        table = read_processes(proc)
        session = session_ancestor(os.getpid() if pid is None else pid,
                                   str(data.get("session_id")), table)
        if session is None:
            return 0, None
        found = watcher_below(session, project, table)
    if found:
        return 0, None
    return REFUSE, (f"No event watcher runs. Start it as a background command: "
                    f"jig orch {project} events --next [<unit ID> ...]")


def run_guard(stdin):
    """Run the end-of-turn hook; return its exit code. A fault of its own passes."""
    try:
        code, line = guard(stdin.read(), os.environ)
    except Exception:  # noqa: BLE001 - the hook never refuses for a fault of its own
        return 0
    if line:
        print(line, file=sys.stderr)
    return code


def is_jigs(handler):
    return isinstance(handler, dict) and MARK in str(handler.get("command", ""))


def entry(matcher, word):
    handler = {"type": "command", "command": f"{COMMAND} {word}", "timeout": TIMEOUT_SECONDS}
    group = {"hooks": [handler]}
    if matcher is not None:
        group = {"matcher": matcher, **group}
    return group


def read_settings(path):
    """Return the settings of a file as a dict; a missing file gives an empty one."""
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise SettingsError(f"cannot read {path}: {error.strerror}") from None
    try:
        settings = json.loads(text)
    except ValueError as error:
        raise SettingsError(f"{path} is not JSON: {error}") from None
    if not isinstance(settings, dict):
        raise SettingsError(f"{path} does not hold an object")
    return settings


def with_hooks(settings, path="the settings"):
    """Return the settings with jig's hooks, in place of any of jig's hooks they held.

    Every other key, and every hook that is not jig's, stays as it was, so the
    result of a second call equals that of the first.
    """
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        raise SettingsError(f"{path} has a hooks that is not an object")
    merged = {}
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            raise SettingsError(f"{path} has hooks.{event} that is not a list")
        kept = []
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list) or not any(map(is_jigs, handlers)):
                kept.append(group)
                continue
            others = [handler for handler in handlers if not is_jigs(handler)]
            if others:
                kept.append({**group, "hooks": others})
        # An event whose only entries were jig's goes, so no empty list is left behind.
        if kept or not groups:
            merged[event] = kept
    for event, matcher, word in (*HOOKS, GUARD_HOOK):
        merged.setdefault(event, []).append(entry(matcher, word))
    return {**settings, "hooks": merged}


def missing_hooks(settings):
    """Return the events of HOOKS that have no entry of jig with the word of that event."""
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    hooks = hooks if isinstance(hooks, dict) else {}
    missing = []
    for event, _matcher, word in HOOKS:
        groups = hooks.get(event)
        handlers = [handler for group in (groups if isinstance(groups, list) else [])
                    if isinstance(group, dict) and isinstance(group.get("hooks"), list)
                    for handler in group["hooks"]]
        if not any(is_jigs(handler) and last_word(handler) == word for handler in handlers):
            missing.append(event)
    return missing


def last_word(handler):
    try:
        words = shlex.split(str(handler.get("command", "")))
    except ValueError:
        return None
    return words[-1] if words else None


def settings_path():
    return pathlib.Path.home() / ".claude" / "settings.json"


def check_settings(path):
    """Raise SettingsError when the hooks could not be written into the file."""
    path = pathlib.Path(path).resolve()
    with_hooks(read_settings(path), path)
    folder = path.parent if path.parent.exists() else path.parent.parent
    if path.exists() and not os.access(path, os.W_OK):
        raise SettingsError(f"cannot write {path}")
    if not os.access(folder, os.W_OK | os.X_OK):
        raise SettingsError(f"cannot write in {folder}")


def write_hooks(path):
    """Write jig's hooks into a settings file; return "written", or "kept" when they were."""
    path = pathlib.Path(path).resolve()
    settings = read_settings(path)
    updated = with_hooks(settings, path)
    if path.exists() and updated == settings:
        return "kept"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o7777 if path.exists() else 0o600
    descriptor, scratch = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(updated, stream, indent=2)
            stream.write("\n")
        os.chmod(scratch, mode)
        os.replace(scratch, path)
    except BaseException:
        os.unlink(scratch)
        raise
    return "written"


def main(argv):
    if argv == [GUARD_WORD]:
        return run_guard(sys.stdin)
    try:
        if len(argv) == 1 and argv[0] in WORDS:
            run_hook(argv[0], sys.stdin)
    except Exception:  # noqa: BLE001 - the same reason as in run_hook
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
