import os
import shutil

from tests.support import ROOT, TempTestCase, run

TERMS = ROOT / "libexec" / "jig-terms"

# The private words of the fixture project. They stand on lines 3 and 5 of its
# terms file, after a note, a blank line and a line of spaces, which hold no term.
FIRST, SECOND = "Quuxwidget", "Zorbleck"
TERMS_TEXT = f"# words that never go public\n\n{FIRST}\n   \n  {SECOND}  \n"
FIRST_LINE, SECOND_LINE = "terms.txt line 3", "terms.txt line 5"


class TermsCase(TempTestCase):
    """A -dev clone with a terms file and a clean product clone beside it.

    The conf file names the line 0.4, so the tags v0.4.<n> mark its releases.
    """

    def setUp(self):
        super().setUp()
        self.dev = self.git_init(self.tmp / "demo-dev")
        self.write(self.dev, {"terms.txt": TERMS_TEXT})
        self.git_commit_all(self.dev)
        conf = self.home / ".config" / "jig" / "demo.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text(f"REPO={self.dev}\nBRANCH=0.4\n", encoding="utf-8")
        self.product = self.git_init(self.tmp / "demo")
        self.write(self.product, {"src/tool.py": "print('a public tool')\n",
                                  "README.md": "A tool.\n", ".gitignore": "build/\n"})
        self.commit("Add the tool")

    def git(self, *args):
        result = run(["git", "-C", self.product, *args], env=self.env())
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def write(self, root, files):
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(text, bytes):
                path.write_bytes(text)
            else:
                path.write_text(text, encoding="utf-8")

    def commit(self, message, files=None):
        """Commit the product's tree with the message; return the new commit's hash.

        With no files, a counter file changes, so that the commit is not empty and its
        message is the only place a word of it stands.
        """
        self.count = getattr(self, "count", 0) + 1
        self.write(self.product, files or {"count.txt": f"{self.count}\n"})
        self.git("add", "-A")
        self.git("commit", "-q", "--no-verify", "-m", message)
        return self.git("rev-parse", "HEAD")

    def terms(self, *args):
        return run([TERMS, *(args or ("check", "demo"))], env=self.env())

    def assert_found(self, result, lines):
        """The run exits 1, prints exactly these lines and neither private word."""
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), lines)
        printed = (result.stdout + result.stderr).casefold()
        self.assertNotIn(FIRST.casefold(), printed)
        self.assertNotIn(SECOND.casefold(), printed)

    def assert_failed(self, result, words):
        """The run exits 1 with one line on stderr that holds the words, and no match."""
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertIn(words, result.stderr)


class TermsCleanTest(TermsCase):
    def test_a_clean_tree_exits_zero_and_prints_nothing(self):
        result = self.terms()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_an_ignored_file_is_not_read(self):
        # A build output that git ignores holds a term; git does not list it, so the
        # run stays clean.
        self.write(self.product, {"build/out.txt": f"{FIRST}\n"})
        self.assertEqual(self.terms().returncode, 0)

    def test_a_directory_with_clean_files_exits_zero(self):
        staged = self.tmp / "staged"
        self.write(staged, {"pkg.tar": b"\x00\x01public bytes\xff\n", "SHA256SUMS": "00 pkg\n"})
        result = self.terms("check", "demo", str(staged))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_help_gives_the_usage_and_exits_zero(self):
        result = self.terms("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("usage: jig terms check <project> [<directory> | --staged <work tree> "
                      "| --message <file>]", result.stdout)


class TermsMatchTest(TermsCase):
    def test_a_term_in_a_tracked_file_gives_its_place_and_terms_line(self):
        # The term stands in other letters' case and inside a longer word; it still
        # matches, and the line names the terms line instead of the word.
        self.commit("Add notes", {"docs/notes.md": "intro\nsee the "
                                  f"{FIRST.upper()}s here\n"})
        self.assert_found(self.terms(), [f"demo/docs/notes.md:2: {FIRST_LINE}"])

    def test_a_term_in_a_new_file_that_git_does_not_ignore_is_found(self):
        self.write(self.product, {"draft.txt": f"by {SECOND.lower()}\n"})
        self.assert_found(self.terms(), [f"demo/draft.txt:1: {SECOND_LINE}"])

    def test_one_term_twice_on_a_line_gives_one_line_and_two_terms_give_two(self):
        self.commit("Add a page", {"page.txt": f"{FIRST} and {FIRST}\n{SECOND} {FIRST}\n"})
        self.assert_found(self.terms(), [f"demo/page.txt:1: {FIRST_LINE}",
                                         f"demo/page.txt:2: {FIRST_LINE}",
                                         f"demo/page.txt:2: {SECOND_LINE}"])

    def test_a_term_in_a_path_is_masked_in_every_line(self):
        # The file's name holds one term and its text the other: both lines print the
        # path with the term in it replaced, so neither word is printed.
        self.commit("Add a file", {f"docs/{SECOND.lower()}-notes.md": f"{FIRST}\n"})
        self.assert_found(self.terms(), [f"demo/docs/***-notes.md: {SECOND_LINE} in the path",
                                         f"demo/docs/***-notes.md:1: {FIRST_LINE}"])

    def test_a_term_in_a_staged_file_is_found_in_its_bytes_at_any_depth(self):
        staged = self.tmp / "staged"
        self.write(staged, {"deep/er/pkg.bin": b"\x00\xfe\xff" + FIRST.encode() + b"\x00\n",
                            "SHA256SUMS": "00 pkg\n"})
        result = self.terms("check", "demo", str(staged))
        self.assert_found(result, [f"{staged}/deep/er/pkg.bin:1: {FIRST_LINE}"])

    def test_a_term_in_the_name_of_the_directory_itself_is_no_match(self):
        # The directory that holds the staged files has a term in its name, and its
        # files hold none: the place of the directory is not published, so the run
        # exits 0 and prints nothing.
        staged = self.tmp / f"release-{SECOND.lower()}"
        self.write(staged, {"pkg.tar": b"public bytes\n", "SHA256SUMS": "00 pkg\n"})
        result = self.terms("check", "demo", str(staged))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_a_term_in_a_file_under_a_directory_with_a_term_gives_one_line_masked(self):
        # The directory's name holds one term and a file under it the other, in its
        # bytes: one line, for the bytes, whose path has the directory's term masked.
        staged = self.tmp / f"release-{SECOND.lower()}"
        self.write(staged, {"pkg.bin": b"\x00" + FIRST.encode() + b"\n"})
        result = self.terms("check", "demo", str(staged))
        self.assert_found(result, [f"{self.tmp}/release-***/pkg.bin:1: {FIRST_LINE}"])


class TermsMessageTest(TermsCase):
    def test_a_term_in_a_message_after_the_last_release_gives_one_line(self):
        self.commit(f"Mention {FIRST} before the release")
        self.git("tag", "v0.4.0")
        self.commit("A public change")
        self.assertEqual(self.terms().returncode, 0)
        after = self.commit(f"Mention {SECOND.upper()} after the release")
        self.assert_found(self.terms(), [f"commit {after}: {SECOND_LINE}"])

    def test_the_newest_release_by_version_bounds_the_messages(self):
        # Tags 9 and 10 of the line: by version 10 is newer, though it sorts first by
        # text. A tag of another line is not a release of this one.
        self.commit(f"First {FIRST}")
        self.git("tag", "v0.4.9")
        self.commit(f"Second {FIRST}")
        self.git("tag", "v0.4.10")
        last = self.commit(f"Third {FIRST}")
        self.git("tag", "v0.5.0")
        self.assert_found(self.terms(), [f"commit {last}: {FIRST_LINE}"])

    def test_a_tag_that_head_does_not_reach_is_not_the_last_release(self):
        # The tag sits on a side branch, so every commit of HEAD counts.
        early = self.commit(f"Early {FIRST}")
        self.git("checkout", "-q", "-b", "side")
        self.commit("Side work")
        self.git("tag", "v0.4.3")
        self.git("checkout", "-q", "-")
        self.assert_found(self.terms(), [f"commit {early}: {FIRST_LINE}"])

    def test_with_no_release_every_commit_counts(self):
        first = self.commit(f"Start with {FIRST}")
        second = self.commit(f"Then {SECOND}")
        self.assert_found(self.terms(), [f"commit {second}: {SECOND_LINE}",
                                         f"commit {first}: {FIRST_LINE}"])


class TermsFailureTest(TermsCase):
    def test_a_missing_terms_file_fails_with_one_line(self):
        (self.dev / "terms.txt").unlink()
        self.assert_failed(self.terms(), f"terms file {self.dev / 'terms.txt'} does not exist")

    def test_an_unreadable_terms_file_fails_with_one_line(self):
        path = self.dev / "terms.txt"
        path.chmod(0)
        self.addCleanup(path.chmod, 0o644)
        if os.access(path, os.R_OK):
            self.skipTest("this account reads a file of mode 0")
        self.assert_failed(self.terms(), f"cannot read terms file {path}")

    def test_a_terms_file_with_only_notes_and_blank_lines_fails(self):
        self.write(self.dev, {"terms.txt": "# nothing yet\n\n  \n"})
        self.assert_failed(self.terms(), f"terms file {self.dev / 'terms.txt'} holds no term")

    def test_an_empty_terms_file_fails(self):
        self.write(self.dev, {"terms.txt": ""})
        self.assert_failed(self.terms(), "holds no term")

    def test_a_missing_product_clone_fails(self):
        # The -dev clone of the project other has its terms but no product clone
        # beside it or inside it: the check fails and names the place beside it.
        other = self.git_init(self.tmp / "other-dev")
        self.write(other, {"terms.txt": TERMS_TEXT})
        conf = self.home / ".config" / "jig" / "other.conf"
        conf.write_text(f"REPO={other}\nBRANCH=0.4\n", encoding="utf-8")
        self.assert_failed(self.terms("check", "other"),
                           f"no product clone at {self.tmp / 'other'}")

    def test_a_missing_directory_fails(self):
        missing = self.tmp / "nowhere"
        self.assert_failed(self.terms("check", "demo", str(missing)),
                           f"{missing} is not a directory")

    def test_a_project_without_a_conf_file_fails(self):
        self.assert_failed(self.terms("check", "absent"), "absent.conf")


class TermsAddedTest(TermsCase):
    """The options of the hooks: what the next commit stages, and its message.

    HEAD holds the first term in old.txt, and the product's history holds it in a
    message.
    """

    def setUp(self):
        super().setUp()
        self.commit(f"Note {FIRST}", {"old.txt": f"plain\nan old {FIRST}\n"})

    def staged(self, env=None):
        return run([TERMS, "check", "demo", "--staged", self.product],
                   env=env or self.env())

    def test_the_check_without_the_options_still_reads_the_whole_product(self):
        # A staged file adds the second term. The check of the whole product prints the
        # old match, the new one and the message, in the same lines as before the
        # options; the staged check prints only the new match.
        self.write(self.product, {"new.txt": f"one\n{SECOND}\n"})
        self.git("add", "new.txt")
        head = self.git("rev-parse", "HEAD")
        self.assert_found(self.terms(), ["demo/new.txt:2: " + SECOND_LINE,
                                         "demo/old.txt:2: " + FIRST_LINE,
                                         f"commit {head}: {FIRST_LINE}"])
        self.assert_found(self.staged(), ["demo/new.txt:2: " + SECOND_LINE])

    def test_a_staged_tree_that_adds_no_match_exits_zero(self):
        self.write(self.product, {"README.md": "A tool.\nMore.\n"})
        self.git("add", "-A")
        result = self.staged()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_a_moved_file_adds_only_its_path_whatever_the_config_says(self):
        # The account's config turns rename detection off, which would show the move as
        # a new file with the old match in it. The check finds the rename all the same:
        # a clean new path exits 0, and a new path with a term names only the path.
        self.git("config", "diff.renames", "false")
        self.git("mv", "old.txt", "kept.txt")
        result = self.staged()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.git("mv", "kept.txt", f"{SECOND}.txt")
        self.assert_found(self.staged(), [f"demo/***.txt: {SECOND_LINE} in the path"])

    def link(self, name, target):
        """Make name in the product a symbolic link to target, in place of a file."""
        path = self.product / name
        if path.is_symlink() or path.is_file():
            path.unlink()
        path.symlink_to(target)

    def unlinked_write(self, name, text):
        """Put a file at name in place of a link, never writing through the link."""
        (self.product / name).unlink()
        self.write(self.product, {name: text})

    def nested_repository(self, name):
        """Make a repository with two files and one commit at name in the product.

        Staging it adds a gitlink, the entry of a submodule. Two files make a diff of
        its own content show two file sections for that one entry.
        """
        path = self.product / name
        if path.is_file():
            path.unlink()
        inner = self.git_init(path)
        self.write(inner, {"a.txt": "inside\n", "b.txt": "also inside\n"})
        self.git_commit_all(inner)

    def stage_all(self):
        self.git("-c", "advice.addEmbeddedRepo=false", "add", "-A")

    def test_a_type_change_that_adds_no_match_passes(self):
        # HEAD holds a link and a plain file beside old.txt, which holds a term. The
        # commit makes old.txt a link, the link a file and the plain file a submodule,
        # all with clean contents: the old term is only deleted, so nothing counts.
        self.commit("Add a link and a module", {"module": "a placeholder\n"})
        self.link("pointer", "README.md")
        self.commit("Add the link", {"README.md": "A tool.\n"})
        self.link("old.txt", "README.md")
        self.unlinked_write("pointer", "plain text\n")
        self.nested_repository("module")
        self.stage_all()
        result = self.staged()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_a_type_change_that_adds_a_match_is_refused_with_its_place(self):
        # The new content of each changed type holds a term: the target of a link, a
        # file in place of a link, a file in place of a submodule. A file after them
        # adds one too, so a section paired with the wrong file would show.
        self.link("pointer", "README.md")
        self.nested_repository("module")
        self.write(self.product, {"zeta.txt": "plain\n"})
        self.stage_all()
        self.git("commit", "-q", "--no-verify", "-m", "Add a link and a module")
        self.link("old.txt", f"notes/{SECOND}")
        self.unlinked_write("pointer", f"plain\n{SECOND}\n")
        shutil.rmtree(self.product / "module")
        self.write(self.product, {"module": f"one\n{FIRST}\n",
                                  "zeta.txt": f"{SECOND}\nplain\n"})
        self.stage_all()
        self.assert_found(self.staged(), ["demo/module:2: " + FIRST_LINE,
                                          "demo/old.txt:1: " + SECOND_LINE,
                                          "demo/pointer:2: " + SECOND_LINE,
                                          "demo/zeta.txt:1: " + SECOND_LINE])

    def test_the_submodule_form_of_the_config_does_not_change_the_result(self):
        # A new submodule and a new file with a term are staged. With the config's
        # log form a submodule has no file section, and with its diff form it has one
        # for each of its files; in each case the check finds the one match.
        self.nested_repository("lib/inner")
        self.write(self.product, {"zeta.txt": f"plain\n{SECOND}\n"})
        self.stage_all()
        for form in ("short", "log", "diff"):
            with self.subTest(form=form):
                self.git("config", "diff.submodule", form)
                self.assert_found(self.staged(), ["demo/zeta.txt:2: " + SECOND_LINE])

    def test_a_new_submodule_that_the_config_ignores_still_counts_its_path(self):
        # The config tells git diff to leave out every submodule, which would hide
        # a new one whose path holds a term.
        self.git("config", "diff.ignoreSubmodules", "all")
        self.nested_repository(f"{SECOND}-module")
        self.stage_all()
        self.assert_found(self.staged(), [f"demo/***-module: {SECOND_LINE} in the path"])

    def test_a_term_in_a_directory_that_head_holds_does_not_count_in_a_new_path(self):
        # HEAD holds the directory docs/<second term>. A new file in it and in a new
        # directory below it pass, and so does a file moved into it, since their only
        # match is in that old directory's name.
        self.commit("Add notes", {f"docs/{SECOND}/a.txt": "notes\n"})
        self.write(self.product, {f"docs/{SECOND}/b.txt": "more notes\n",
                                  f"docs/{SECOND}/deeper/c.txt": "deeper notes\n"})
        self.git("mv", "old.txt", f"docs/{SECOND}/old.txt")
        self.stage_all()
        result = self.staged()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_a_new_directory_whose_name_holds_a_term_is_refused(self):
        # HEAD holds docs/<second term>, but not the longer directory name that starts
        # with it, nor a directory with the first term below the old one: both are new.
        self.commit("Add notes", {f"docs/{SECOND}/a.txt": "notes\n"})
        self.write(self.product, {f"docs/{SECOND}x/c.txt": "notes\n",
                                  f"docs/{SECOND}/{FIRST}-dir/d.txt": "notes\n"})
        self.stage_all()
        self.assert_found(self.staged(),
                          [f"demo/docs/***/***-dir/d.txt: {FIRST_LINE} in the path",
                           f"demo/docs/***x/c.txt: {SECOND_LINE} in the path"])

    def test_a_renamed_file_whose_new_name_holds_a_term_is_refused(self):
        # The file stays in a directory that HEAD holds, under a new name with a term.
        self.commit("Add notes", {"docs/a.txt": "notes\n"})
        self.git("mv", "docs/a.txt", f"docs/{SECOND}.txt")
        self.assert_found(self.staged(), [f"demo/docs/***.txt: {SECOND_LINE} in the path"])

    def test_a_binary_file_that_the_commit_changes_is_read_whole(self):
        # git shows the file as binary, so its changed lines are not known: the whole
        # staged file is read, and its old match counts too.
        self.commit("Add data", {"data.bin": b"\x00\x01\n" + FIRST.encode() + b"\n"})
        self.write(self.product, {"data.bin": b"\x00\x02\n" + FIRST.encode() + b"\n"})
        self.git("add", "-A")
        self.assert_found(self.staged(), ["demo/data.bin:2: " + FIRST_LINE])

    def test_a_deleted_file_with_a_match_adds_nothing(self):
        self.git("rm", "-q", "old.txt")
        result = self.staged()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_index_that_git_index_file_names_is_read(self):
        # The default index is clean; another index stages the second term, as git
        # commit -a does for its hook.
        self.write(self.product, {"README.md": f"A tool by {SECOND}.\n"})
        index = self.tmp / "other-index"
        env = self.env(GIT_INDEX_FILE=str(index))
        self.assertEqual(run(["git", "-C", self.product, "read-tree", "HEAD"],
                             env=env).returncode, 0)
        self.assertEqual(run(["git", "-C", self.product, "add", "README.md"],
                             env=env).returncode, 0)
        self.assertEqual(self.staged().returncode, 0)
        self.assert_found(self.staged(env), ["demo/README.md:1: " + SECOND_LINE])

    def test_a_message_file_counts_every_line_comments_too(self):
        # git adds comment lines to a message made in an editor, and they hold the
        # paths of the commit, so they are read like the others.
        message = self.tmp / "message.txt"
        message.write_text(f"Change the tool\n\n# {SECOND} in a comment\n{FIRST}\n",
                           encoding="utf-8")
        result = run([TERMS, "check", "demo", "--message", message], env=self.env())
        self.assert_found(result, ["message:3: " + SECOND_LINE, "message:4: " + FIRST_LINE])
        message.write_text("Change the tool\n", encoding="utf-8")
        result = run([TERMS, "check", "demo", "--message", message], env=self.env())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_place_that_cannot_be_read_fails_with_one_line(self):
        self.assert_failed(run([TERMS, "check", "demo", "--message", self.tmp / "absent"],
                               env=self.env()), "cannot read")
        plain = self.tmp / "plain"
        plain.mkdir()
        self.assert_failed(run([TERMS, "check", "demo", "--staged", plain], env=self.env()),
                           "git rev-parse failed")


def catalogs_not_read(count):
    """The line on stderr for count catalog files whose contents were not read."""
    return (f"jig terms check: {count} files of translation catalogs not read "
            "(i18n/<tag>/, tag not en)")


class TermsCatalogTest(TermsCase):
    """Translation catalogs: files in a directory per language under the catalog
    directory, as fr or en-US.

    For a language other than English, their paths are read and their contents
    are not, in the product tree, in a directory and in a staged commit.
    """

    def assert_not_read(self, result, count):
        """The run exits 0, prints no match and only the line with the count."""
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr.splitlines(), [catalogs_not_read(count)])

    def test_a_term_in_a_french_catalog_of_the_product_is_not_read(self):
        # Two French catalog files hold a term in their contents: no match, exit 0,
        # and one line on stderr that counts both files.
        self.commit("Add French", {"i18n/fr/app.ftl": f"titre = {FIRST}\n",
                                   "i18n/fr/help.ftl": f"aide = {SECOND}\n"})
        self.assert_not_read(self.terms(), 2)

    def test_a_term_in_an_english_catalog_of_the_product_is_found(self):
        # The catalogs en and en-US are English, so their contents are read: each
        # term gives its match, exit 1, and no line of unread catalogs.
        self.commit("Add English", {"i18n/en/app.ftl": f"title = {FIRST}\n",
                                    "i18n/en-US/app.ftl": f"title = {SECOND}\n"})
        result = self.terms()
        self.assert_found(result, [f"demo/i18n/en-US/app.ftl:1: {SECOND_LINE}",
                                   f"demo/i18n/en/app.ftl:1: {FIRST_LINE}"])
        self.assertEqual(result.stderr, "")

    def test_a_term_in_the_name_of_a_french_catalog_file_is_found_in_the_path(self):
        # The file name holds one term and the contents the other: the path is
        # still read and gives its match, while the contents give none.
        self.commit("Add French", {f"i18n/fr/{SECOND.lower()}.ftl": f"titre = {FIRST}\n"})
        result = self.terms()
        self.assert_found(result, [f"demo/i18n/fr/***.ftl: {SECOND_LINE} in the path"])
        self.assertEqual(result.stderr.splitlines(), [catalogs_not_read(1)])

    def test_a_part_that_is_no_language_tag_and_a_file_named_by_a_tag_are_read(self):
        # FR is not lower case, french is too long, and the third file is named by
        # the tag fr itself, so none of them is in a catalog: each term is found.
        self.commit("Add files", {"i18n/FR/app.ftl": f"{FIRST}\n",
                                  "i18n/french/app.ftl": f"{SECOND}\n",
                                  "po/i18n/fr": f"{FIRST}\n"})
        result = self.terms()
        self.assert_found(result, [f"demo/i18n/FR/app.ftl:1: {FIRST_LINE}",
                                   f"demo/i18n/french/app.ftl:1: {SECOND_LINE}",
                                   f"demo/po/i18n/fr:1: {FIRST_LINE}"])
        self.assertEqual(result.stderr, "")

    def unpacked(self, tag):
        """A folder of unpacked archives, as a release unpacks its tar archive.

        The term stands in a catalog of a vendored library, deep in the archive.
        """
        folder = self.tmp / "unpacked"
        self.write(folder, {
            f"demo-0.4.1.tar.gz/demo-0.4.1/vendor/lib/i18n/{tag}/lib.ftl": f"mon = {FIRST}\n",
            "demo-0.4.1.tar.gz/demo-0.4.1/README.md": "A tool.\n"})
        return folder

    def test_a_french_catalog_deep_in_an_unpacked_archive_is_not_read(self):
        self.assert_not_read(self.terms("check", "demo", str(self.unpacked("fr"))), 1)

    def test_an_english_catalog_deep_in_an_unpacked_archive_is_read(self):
        folder = self.unpacked("en")
        result = self.terms("check", "demo", str(folder))
        self.assert_found(result, [f"{folder}/demo-0.4.1.tar.gz/demo-0.4.1/vendor/lib/i18n/"
                                   f"en/lib.ftl:1: {FIRST_LINE}"])

    def test_help_tells_how_translation_catalogs_are_read(self):
        # The help text gives the rule in words, with the line it prints.
        result = self.terms("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Translation catalogs in languages other than English are read by "
                      "path only", result.stdout)
        self.assertIn(catalogs_not_read("<n>"), result.stdout)

    def test_a_line_that_a_commit_adds_to_a_french_catalog_is_not_read(self):
        # The staged commit adds a French catalog file with a term in a line, and
        # the term is not in its path: no match, exit 0, and the line on stderr.
        self.write(self.product, {"i18n/fr/app.ftl": f"titre = {FIRST}\n"})
        self.git("add", "-A")
        self.assert_not_read(run([TERMS, "check", "demo", "--staged", self.product],
                                 env=self.env()), 1)


class TermsUsageTest(TermsCase):
    def test_usage_errors_exit_two(self):
        for args in ([], ["check"], ["scan", "demo"], ["check", "Bad/Name"],
                     ["check", "demo", "a", "b"], ["check", "demo", "--staged"],
                     ["check", "demo", "--message"], ["check", "demo", "--other", "x"],
                     ["check", "demo", "--staged", "a", "b"]):
            with self.subTest(args=args):
                result = run([TERMS, *args], env=self.env())
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage: jig terms check", result.stderr)

