"""Tests of jig hold and jig unhold, which set and clear the hold that jig batch stops on.

Each test uses a hold directory of its own in place of /run/jig/hold, and a root of its
own in place of /srv/jig, where --until writes the end point of a hold.
"""

import datetime
import os
import re
import unittest

from tests.support import ROOT, TempTestCase, run


def later(seconds):
    """Return the time that many seconds from now, in the form that --until takes."""
    moment = datetime.datetime.now().astimezone() + datetime.timedelta(seconds=seconds)
    return moment.isoformat(timespec="seconds")


class HoldTest(TempTestCase):

    def setUp(self):
        super().setUp()
        self.hold_dir = self.tmp / "hold"
        self.hold_dir.mkdir()
        self.srv = self.tmp / "srv"

    def tool(self, name, *args, hold_dir=None):
        env = self.env(JIG_HOLD_DIR=str(hold_dir or self.hold_dir), JIG_SRV=str(self.srv))
        return run([ROOT / "libexec" / f"jig-{name}", *args], env=env)

    def end_file(self):
        return self.srv / "hold" / "demo.until"

    def end_fields(self):
        """Return the four fields of the end point file: written, kind, value, hold line."""
        return self.end_file().read_text(encoding="utf-8").rstrip("\n").split(" ", 3)

    def hold_line(self):
        return (self.hold_dir / "demo").read_text(encoding="utf-8").rstrip("\n")

    def test_hold_writes_the_hold_file_and_unhold_removes_it(self):
        held = self.tool("hold", "demo")
        self.assertEqual(held.returncode, 0, held.stderr)
        self.assertTrue((self.hold_dir / "demo").is_file())
        cleared = self.tool("unhold", "demo")
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertFalse((self.hold_dir / "demo").exists())

    def test_a_hold_touches_no_other_project(self):
        (self.hold_dir / "other").write_text("held\n")
        self.assertEqual(self.tool("hold", "demo").returncode, 0)
        self.assertEqual(self.tool("unhold", "demo").returncode, 0)
        self.assertTrue((self.hold_dir / "other").is_file())

    def test_hold_and_unhold_are_safe_to_run_twice(self):
        # The second hold keeps the file and says so; the second unhold finds no file
        # and still exits 0.
        self.assertEqual(self.tool("hold", "demo").returncode, 0)
        again = self.tool("hold", "demo")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("held already", again.stdout)
        self.assertTrue((self.hold_dir / "demo").is_file())
        self.assertEqual(self.tool("unhold", "demo").returncode, 0)
        again = self.tool("unhold", "demo")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("not held", again.stdout)
        self.assertFalse((self.hold_dir / "demo").exists())

    def test_hold_refuses_when_the_hold_directory_is_missing(self):
        # The host makes the directory at boot; without it the hold cannot be set.
        result = self.tool("hold", "demo", hold_dir=self.tmp / "missing")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("refused", result.stderr)

    def test_a_bad_project_name_is_a_usage_error(self):
        for name in ("hold", "unhold"):
            with self.subTest(name):
                result = self.tool(name, "../demo")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(f"usage: jig {name}", result.stderr)

    def test_unhold_until_an_id_removes_the_hold_and_writes_the_end_point(self):
        # The end point holds again at the report OK of u7 and owns no hold line. The
        # folder is made group-writable with setgid, the file group-writable, and the
        # state line comes after the command's own line.
        (self.hold_dir / "demo").write_text("held 2026-12-01T10:00:00+00:00\n")
        result = self.tool("unhold", "demo", "--until", "u7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.hold_dir / "demo").exists())
        written, kind, value, owned = self.end_fields()
        self.assertEqual((kind, value, owned), ("hold-at-ok", "u7", "-"))
        self.assertRegex(written, r"^[0-9-]{10}T[0-9:]{8}[+-][0-9:]{5}$")
        self.assertEqual(self.end_file().parent.stat().st_mode & 0o7777, 0o2775)
        self.assertEqual(self.end_file().stat().st_mode & 0o777, 0o664)
        self.assertEqual(result.stdout.splitlines()[-1],
                         "hold: not held until u7 reports OK, then held")

    def test_hold_until_a_time_writes_the_line_that_its_end_point_owns(self):
        # With no hold file, the command writes "held <now> until <time>", and the end
        # point unholds at that time and owns that line.
        until = later(600)
        result = self.tool("hold", "demo", "--until", until)
        self.assertEqual(result.returncode, 0, result.stderr)
        line = self.hold_line()
        self.assertRegex(line, r"^held \S+ until " + re.escape(until) + "$")
        _, kind, value, owned = self.end_fields()
        self.assertEqual((kind, value, owned), ("unhold-at", until, line))
        self.assertTrue(result.stdout.splitlines()[-1].endswith(
            f" until {until[11:16]}, then unheld"), result.stdout)

    def test_hold_until_takes_over_only_the_line_of_an_earlier_end_point(self):
        # Over the line of an actor's hold, the new line is written and owned. Over the
        # line of a plain hold, which can be the weekly credit stop's, the file stays
        # and the end point owns no line.
        actor = "held 2026-12-01T10:00:00+00:00 at the end point hold-at-ok u7"
        (self.hold_dir / "demo").write_text(actor + "\n")
        self.assertEqual(self.tool("hold", "demo", "--until", later(600)).returncode, 0)
        self.assertIn(" until ", self.hold_line())
        self.assertEqual(self.end_fields()[3], self.hold_line())
        self.assertEqual(self.tool("unhold", "demo").returncode, 0)
        self.assertEqual(self.tool("hold", "demo").returncode, 0)
        plain = self.hold_line()
        result = self.tool("hold", "demo", "--until", later(600))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.hold_line(), plain)
        self.assertEqual(self.end_fields()[3], "-")
        self.assertIn("does not own", result.stdout)

    def test_unhold_until_a_time_writes_an_end_point_that_holds_again(self):
        until = later(600)
        self.assertEqual(self.tool("hold", "demo").returncode, 0)
        result = self.tool("unhold", "demo", "--until", until)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.hold_dir / "demo").exists())
        self.assertEqual(self.end_fields()[1:], ["hold-at", until, "-"])

    def test_a_new_until_replaces_the_end_point_and_a_plain_command_removes_it(self):
        self.assertEqual(self.tool("unhold", "demo", "--until", "u7").returncode, 0)
        self.assertEqual(self.tool("unhold", "demo", "--until", "u8").returncode, 0)
        self.assertEqual(self.end_fields()[1:3], ["hold-at-ok", "u8"])
        self.assertEqual(self.tool("hold", "demo").returncode, 0)
        self.assertFalse(self.end_file().exists())
        self.assertEqual(self.tool("unhold", "demo", "--until", "u7").returncode, 0)
        self.assertEqual(self.tool("unhold", "demo").returncode, 0)
        self.assertFalse(self.end_file().exists())

    @unittest.skipIf(os.geteuid() == 0, "root removes files from a read-only folder")
    def test_a_failed_removal_of_the_end_point_still_leaves_the_project_held(self):
        # The folder of the end points is read-only, as for an account that can write
        # only the hold folder. Plain jig hold exits 1 with the line that names the end
        # point it cannot remove, and the project is held with a plain line, both with
        # no hold file before and over the line that an end point of hold --until owns,
        # which that end point could otherwise remove at its time.
        for before in ("unhold", "hold"):
            with self.subTest(before):
                (self.hold_dir / "demo").unlink(missing_ok=True)
                self.assertEqual(self.tool(before, "demo", "--until", later(600))
                                 .returncode, 0)
                if before == "hold":
                    self.assertRegex(self.hold_line(), r"^held \S+ until \S+$")
                folder = self.end_file().parent
                folder.chmod(0o555)
                try:
                    result = self.tool("hold", "demo")
                finally:
                    folder.chmod(0o755)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"jig hold: refused: cannot remove {self.end_file()}",
                              result.stderr)
                self.assertRegex(self.hold_line(), r"^held \S+$")
                self.assertTrue(self.end_file().exists())

    def test_a_time_that_has_passed_is_refused_and_changes_nothing(self):
        (self.hold_dir / "demo").write_text("held 2026-12-01T10:00:00+00:00\n")
        for name in ("hold", "unhold"):
            with self.subTest(name):
                result = self.tool(name, "demo", "--until", later(-60))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("not later than now", result.stderr)
                self.assertEqual(self.hold_line(), "held 2026-12-01T10:00:00+00:00")
                self.assertFalse(self.end_file().exists())

    def test_an_id_for_hold_and_a_value_of_no_form_are_usage_errors(self):
        # jig hold --until takes only a time; a word, a time with words or a date that
        # does not exist is neither form.
        cases = (("hold", "u7"), ("hold", "sunday"), ("unhold", "Sunday 8am"),
                 ("unhold", "2026-13-40T08:00"))
        for name, value in cases:
            with self.subTest(f"{name} {value}"):
                result = self.tool(name, "demo", "--until", value)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(f"usage: jig {name}", result.stderr)
                self.assertFalse(self.end_file().exists())

    def test_a_time_without_an_offset_is_local_time(self):
        until = later(600)[:19]
        self.assertEqual(self.tool("unhold", "demo", "--until", until).returncode, 0)
        value = datetime.datetime.fromisoformat(self.end_fields()[2])
        self.assertEqual(value, datetime.datetime.fromisoformat(until).astimezone())
