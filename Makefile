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

# The suite prints the time of each test, slowest first, before its result, so a
# run shows which tests to make shorter. unittest has --durations from Python 3.12.
# The target adds no -v, because -v changes the output of the suite; without it
# the tests under 0.001 s are left out of the table, with one line that says so.
# An older Python runs the suite as before, with one line that says why the table
# is missing.
test:
	@if python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then \
		echo "python3 -m unittest discover -s tests -t . --durations=0"; \
		python3 -m unittest discover -s tests -t . --durations=0; \
	else \
		echo "make: this Python cannot time each test, so the table of test times is missing"; \
		python3 -m unittest discover -s tests -t .; \
	fi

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
