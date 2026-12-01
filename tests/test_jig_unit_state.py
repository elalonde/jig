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

from tests.support import ROOT, TempTestCase, run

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
