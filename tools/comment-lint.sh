#!/bin/bash
# Check comments and docs for private facts. The patterns are shared with the
# commit-msg hook, so they live in one Python module.
#
# usage: comment-lint.sh [<root>]
#
# LINT_TERMS names the file of the private term list, when it is not terms.txt in
# the records clone, the clone beside this one that holds the private records of the
# project. With CI=true and no such file, only the generic patterns are checked.
set -euo pipefail

here=$(dirname -- "$(realpath -- "${BASH_SOURCE[0]}")")
exec python3 "$here/../lib/comment_lint.py" "$@"
