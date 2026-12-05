"""The freeze file beside a unit's lock: its lines, and the length of the freezes of one
start of the lock."""

import datetime
import sys

from tests.support import ROOT, TempTestCase

sys.path.insert(0, str(ROOT / "lib"))

import jig_freeze  # noqa: E402

START = datetime.datetime(2026, 3, 2, 10, 0).astimezone()
MARK = int(START.timestamp())


class FreezeFileTest(TempTestCase):

    def setUp(self):
        super().setUp()
        self.lock = self.tmp / "demo-implementer"
        self.lock.write_text(f"session=demo-impl-u1\nstart={START.isoformat()}\n",
                             encoding="utf-8")

    def write(self, *lines):
        jig_freeze.freeze_path(self.lock).write_text(
            "".join(f"{line}\n" for line in lines), encoding="utf-8")

    def test_the_union_counts_an_overlap_once(self):
        # Two lines of one freeze that overlap, one inside another, one that touches the
        # end of the first, and one apart: 100 to 400 is 300 s, and 1000 to 1050 is 50.
        self.assertEqual(jig_freeze.union_length(
            [(100, 300), (150, 350), (200, 250), (350, 400), (1000, 1050)]), 350)
        self.assertEqual(jig_freeze.union_length([]), 0)

    def test_a_missing_file_is_no_freeze(self):
        self.assertEqual(jig_freeze.frozen_seconds(self.lock, START), 0)

    def test_a_line_of_another_start_counts_as_no_line(self):
        # The line of an earlier run of the unit moves nothing for this start.
        self.write(f"{MARK - 7200}\t{MARK - 7000}\t{MARK - 3000}",
                   f"{MARK}\t{MARK + 60}\t{MARK + 660}")
        self.assertEqual(jig_freeze.frozen_seconds(self.lock, START), 600)

    def test_a_line_that_does_not_parse_spoils_the_whole_file(self):
        # A line with two fields, a line with spaces in place of tabs, and a line that
        # ends before it starts each give None, also beside a good line.
        good = f"{MARK}\t{MARK + 60}\t{MARK + 660}"
        for bad in (f"{MARK}\t{MARK + 60}", f"{MARK} {MARK + 60} {MARK + 660}",
                    f"{MARK}\t{MARK + 660}\t{MARK + 60}"):
            with self.subTest(bad=bad):
                self.write(good, bad)
                self.assertIsNone(jig_freeze.frozen_seconds(self.lock, START))

    def test_each_freeze_adds_one_line(self):
        # Two waits add the same freeze, seen at polls 15 s apart: two lines, which
        # count as one freeze of 615 s.
        jig_freeze.add_freeze(self.lock, START, MARK + 30.7, MARK + 630.2)
        jig_freeze.add_freeze(self.lock, START, MARK + 45, MARK + 645)
        self.assertEqual(jig_freeze.freeze_path(self.lock).read_text(encoding="utf-8"),
                         f"{MARK}\t{MARK + 30}\t{MARK + 630}\n"
                         f"{MARK}\t{MARK + 45}\t{MARK + 645}\n")
        self.assertEqual(jig_freeze.frozen_seconds(self.lock, START), 615)
