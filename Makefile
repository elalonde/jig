# Every tool is a required dependency: a missing one stops the check, so a green
# result always means every stage really ran.
SHELL := /bin/bash

.DEFAULT_GOAL := check
.NOTPARALLEL:
.PHONY: check deps hook test shellcheck comment-lint real-start
.PHONY: version-bump package package-check source-archive

check: deps hook test shellcheck comment-lint

deps:
	@for tool in git python3 shellcheck ssh-keygen tmux; do \
		command -v "$$tool" >/dev/null || { echo "make: $$tool is missing" >&2; exit 1; }; \
	done

# Setting the hooks path in this clone only also overrides any global one. An
# unpacked source archive is not a clone and makes no commits, so it skips this.
# The same path also runs the tracked pre-commit hook, which runs the term check
# of the -dev clone beside this clone, ../jig-dev, so a clone of jig with no -dev
# clone cannot commit after make hook.
hook:
	@if [ -e .git ]; then \
		git config --local core.hooksPath hooks; \
	else \
		echo "make: not a git clone, so no commit-msg hook to install"; \
	fi

# The test modules run side by side, as many as the free CPUs of the host allow;
# JIG_TEST_WORKERS=1 runs them one after the other. The suite prints the time of
# each test, slowest first, before its result, so a run shows which tests to make
# shorter. A Python before 3.12 cannot time a test, and a line then says so.
test:
	@tools/run-tests

shellcheck:
	@files=$$(python3 lib/comment_lint.py --shell-files) && test -n "$$files" && shellcheck $$files

comment-lint:
	tools/comment-lint.sh

# Needs the real account, its tmux and its Claude Code login: a checks row, not in CI.
real-start:
	python3 -m unittest -v tests.real_start

# The release files. version-bump writes VERSION, which the release commit
# carries; the other three read the version from that commit and write into dist/.
# PACKAGE=<file> makes package-check read another package file.
version-bump:
	python3 lib/jig_package.py version-bump "$(VERSION)"

package:
	python3 lib/jig_package.py package

package-check:
	python3 lib/jig_package.py package-check $(PACKAGE)

source-archive:
	python3 lib/jig_package.py source-archive
