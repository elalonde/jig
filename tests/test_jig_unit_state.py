"""The lines that the state hooks write must stay readable by every older jig wait.

The hooks run the file of the newest installed jig, while jig wait runs the version
that a project pins. So an older jig wait reads these lines as soon as an upgrade
moves the current version, and these tests hold each line in the form that jig wait
of this version accepts.
"""

import importlib.machinery
import importlib.util
import json
import sys
import time

from tests.support import ROOT, TempTestCase, run, wait_for

sys.path.insert(0, str(ROOT / "lib"))

import jig_unit_state  # noqa: E402

HOOK = ROOT / "lib" / "jig_unit_state.py"
TIME = "2026-11-30T16:00:00-08:00"


def load_wait():
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader("jig_wait_under_test",
                                                  str(ROOT / "libexec" / "jig-wait"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name,
                                                                             loader))
    loader.exec_module(module)
    return module


WAIT = load_wait()

# Each hook word with the input Claude Code gives it, the exact line it must write,
# and the state word and tool that jig wait must read from that line.
FORMS = (
    ("tool", {"tool_name": "Bash"}, f"busy Bash {TIME}", "busy", "Bash"),
    ("tool", {"tool_name": "AskUserQuestion"}, f"dialog {TIME}", "dialog", None),
    ("tool", {"tool_name": "mcp__some server__read"}, f"busy mcp__someserver__read {TIME}",
     "busy", "mcp__someserver__read"),
    ("tool", {}, f"busy unknown {TIME}", "busy", "unknown"),
    ("model", {}, f"busy model {TIME}", "busy", "model"),
    ("idle", {}, f"idle {TIME}", "idle", None),
    ("dialog", {}, f"dialog {TIME}", "dialog", None),
)


class UnitStateFormTest(TempTestCase):

    def test_each_hook_line_has_its_fixed_form_and_jig_wait_reads_it(self):
        # Each hook word, with a fixed time, gives one exact line; jig wait parses that
        # line to the same state word, tool and time. A new word or one more field in
        # any line fails here before it can reach an older jig wait.
        for word, hook_input, line, state, tool in FORMS:
            with self.subTest(word=word, line=line):
                self.assertEqual(jig_unit_state.state_line(word, json.dumps(hook_input), TIME),
                                 line)
                parsed = WAIT.parse_state(line + "\n")
                self.assertIsNotNone(parsed)
                self.assertEqual((parsed.word, parsed.tool, parsed.written.isoformat()),
                                 (state, tool, TIME))

    def test_the_hook_command_writes_a_file_that_jig_wait_parses(self):
        # The hook runs as Claude Code runs it, with the state file named in its
        # environment; the file it leaves holds one line that jig wait parses to the
        # state of that word.
        path = self.tmp / "unit-state"
        for word, hook_input, _line, state, tool in FORMS:
            with self.subTest(word=word, hook_input=hook_input):
                result = run(["python3", "-I", HOOK, word],
                             env=self.env(JIG_UNIT_STATE=str(path)),
                             stdin=json.dumps(hook_input))
                self.assertEqual((result.returncode, result.stdout), (0, ""))
                parsed = WAIT.parse_state(path.read_text(encoding="utf-8"))
                self.assertIsNotNone(parsed)
                self.assertEqual((parsed.word, parsed.tool), (state, tool))

    def test_the_hook_table_and_command_keep_their_words_and_path(self):
        # The settings of every account name this command and these words, and an
        # older jig start checks for them; the table and the path stay as they are.
        self.assertEqual(jig_unit_state.COMMAND,
                         "python3 -I /opt/jig/current/lib/jig_unit_state.py")
        self.assertEqual(jig_unit_state.HOOKS, (
            ("PreToolUse", "*", "tool"),
            ("PostToolUse", "*", "model"),
            ("PostToolUseFailure", "*", "model"),
            ("UserPromptSubmit", None, "model"),
            ("Stop", None, "idle"),
            ("StopFailure", None, "idle"),
            ("PermissionRequest", "*", "dialog"),
        ))


class FirstToolTest(TempTestCase):
    """The hook of a tool call also writes the time of the first tool call of a start,
    beside the state file, for jig wait to tell the processes of the session from those
    of tool calls."""

    def hook(self, word, state, tool="Bash"):
        env = self.env(JIG_UNIT_STATE=str(state)) if state else self.env()
        return run(["python3", "-I", HOOK, word], env=env,
                   stdin=json.dumps({"tool_name": tool}))

    def test_the_first_tool_call_writes_a_time_that_a_later_call_keeps(self):
        # The first call writes a time that jig wait reads; a call a second later
        # leaves it as it is, while the state file takes the later call's line.
        state = self.tmp / "demo-state"
        first = self.tmp / "demo-first-tool"
        result = self.hook("tool", state)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        written = first.read_text(encoding="utf-8")
        self.assertIsNotNone(WAIT.parse_first_tool(written))
        self.assertEqual(written.count("\n"), 1)
        # The time is in whole seconds, so the second call waits until the clock has
        # passed the next second; a call in the same second could not show a rewrite.
        self.assertTrue(wait_for(lambda: time.time() >= WAIT.parse_first_tool(written) + 1),
                        "the clock did not reach the next second")
        self.hook("tool", state, tool="Read")
        self.assertEqual(first.read_text(encoding="utf-8"), written)
        self.assertTrue(state.read_text(encoding="utf-8").startswith("busy Read "))

    def test_only_the_hook_of_a_tool_call_writes_the_first_tool_file(self):
        state = self.tmp / "demo-state"
        for word in ("model", "idle", "dialog"):
            with self.subTest(word):
                self.hook(word, state)
                self.assertTrue(state.exists())
                self.assertFalse((self.tmp / "demo-first-tool").exists())

    def test_with_no_state_variable_no_first_tool_file_is_written(self):
        # A session that jig start did not start: the hook leaves the account alone.
        result = self.hook("tool", None)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertEqual(list(self.home.rglob("*first-tool*")), [])

    def test_a_state_file_with_another_name_gets_no_first_tool_file(self):
        # With no -state at the end of the name, no file beside it can be named, so
        # none is written; the state line is still written.
        state = self.tmp / "unit-status"
        self.hook("tool", state)
        self.assertTrue(state.exists())
        self.assertEqual(sorted(path.name for path in self.tmp.iterdir()
                                if path.name.startswith("unit")), ["unit-status"])

    def test_a_first_tool_file_that_cannot_be_written_still_gives_the_state_line(self):
        # The longest state file name whose temporary file still fits the limit of a
        # name, 255 bytes: the first-tool name is longer, so its write fails. The hook
        # exits 0 and the state file still takes its line, so the call is never blocked.
        state = self.tmp / ("d" * 239 + "-state")
        result = self.hook("tool", state)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertTrue(state.read_text(encoding="utf-8").startswith("busy Bash "))
        self.assertEqual([path.name for path in self.tmp.iterdir() if path.name[0] == "d"],
                         [state.name])


WATCHER = "jig orch demo events --next u1"


class GuardTest(TempTestCase):
    """The end-of-turn hook of an orchestrator session, with fixture hook inputs and a
    fixture process table in place of /proc."""

    def hook(self, hook_input, project="demo"):
        env = self.env(JIG_ORCH_PROJECT=project) if project else self.env()
        text = hook_input if isinstance(hook_input, str) else json.dumps(hook_input)
        return run(["python3", "-I", HOOK, "guard"], env=env, stdin=text)

    def process(self, proc, pid, parent, *arguments):
        folder = proc / str(pid)
        folder.mkdir(parents=True)
        (folder / "stat").write_text(f"{pid} (x) S {parent} 1 1\n", encoding="utf-8")
        (folder / "cmdline").write_bytes(b"".join(word.encode() + b"\0" for word in arguments))

    def processes(self, watcher_parent):
        """A fixture table: Claude Code of session s1 as 10, a shell under it as 11 that
        runs this hook as 12, and a watcher of demo under the given parent."""
        proc = self.tmp / "proc"
        self.process(proc, 1, 0, "init")
        self.process(proc, 10, 1, "claude", "--session-id", "s1")
        self.process(proc, 11, 10, "bash")
        self.process(proc, 12, 11, "python3", "jig_unit_state.py", "guard")
        self.process(proc, 13, 1, "bash")
        self.process(proc, 20, watcher_parent, "python3", "/opt/jig/0.10.15/libexec/jig-orch",
                     "demo", "events", "--next")
        return proc

    def test_a_session_without_the_project_variable_passes(self):
        result = self.hook({"background_tasks": []}, project=None)
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_a_turn_that_a_refusal_continued_passes(self):
        result = self.hook({"background_tasks": [], "stop_hook_active": True})
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_the_watcher_among_the_background_tasks_passes(self):
        tasks = [{"command": "make check"}, {"command": f"JIG_CTX_SOFT=200000 {WATCHER}"}]
        self.assertEqual(self.hook({"background_tasks": tasks}).returncode, 0)
        tasks = [{"command": f"/opt/jig/current/bin/{WATCHER}"}]
        self.assertEqual(self.hook({"background_tasks": tasks}).returncode, 0)

    def test_no_watcher_among_the_tasks_refuses_with_the_line(self):
        # An empty list, and a list with only the watcher of another project, refuse
        # the end of the turn and tell the model what to start.
        line = ("No event watcher runs. Start it as a background command: "
                "jig orch demo events --next [<unit ID> ...]\n")
        for tasks in ([], [{"command": "jig orch other events --next"}]):
            with self.subTest(tasks=tasks):
                result = self.hook({"background_tasks": tasks})
                self.assertEqual((result.returncode, result.stderr), (2, line))

    def test_input_that_is_not_json_passes(self):
        self.assertEqual(self.hook("not json").returncode, 0)

    def test_without_the_task_list_a_watcher_under_the_session_passes(self):
        # With no list of tasks, the processes decide: a watcher under the Claude Code
        # of the session passes, one beside it refuses, and a hook with no Claude Code
        # of that session above it passes.
        env = {"JIG_ORCH_PROJECT": "demo"}
        hook_input = json.dumps({"session_id": "s1"})
        under = self.processes(watcher_parent=11)
        self.assertEqual(jig_unit_state.guard(hook_input, env, pid=12, proc=under)[0], 0)
        (self.tmp / "proc").rename(self.tmp / "under")
        beside = self.processes(watcher_parent=13)
        self.assertEqual(jig_unit_state.guard(hook_input, env, pid=12, proc=beside)[0], 2)
        other = json.dumps({"session_id": "s2"})
        self.assertEqual(jig_unit_state.guard(other, env, pid=12, proc=beside)[0], 0)

    def test_the_hooks_hold_the_guard_beside_idle_once_and_start_does_not_ask_for_it(self):
        path = self.tmp / ".claude" / "settings.json"
        jig_unit_state.write_hooks(path)
        self.assertEqual(jig_unit_state.write_hooks(path), "kept")
        settings = json.loads(path.read_text(encoding="utf-8"))
        commands = [handler["command"] for group in settings["hooks"]["Stop"]
                    for handler in group["hooks"]]
        self.assertEqual(commands, [f"{jig_unit_state.COMMAND} idle",
                                    f"{jig_unit_state.COMMAND} guard"])
        del settings["hooks"]["Stop"][1]
        self.assertEqual(jig_unit_state.missing_hooks(settings), [])
