"""The two ways jig's tools write a file that another process may read at the same time.

A line is appended in one write, so that two tools that append at once never mix their
lines. A whole file is replaced by a rename, so that a reader sees the old text or the
new one, never a part. The orchestrator's event file, which jig batch, jig wait and the
supervisor loop of jig orch append to, is named here too.
"""

import os
import pathlib
import tempfile

# The event file lives in ~/ws/reviews/<project>/orch/, and the watcher of the
# orchestrator's session prints each line that is appended to it.
EVENTS_FILE = "events.log"


def events_path(project):
    """Return the event file of the project in this account's home."""
    return pathlib.Path.home() / "ws" / "reviews" / project / "orch" / EVENTS_FILE


def append_line(path, line):
    """Append the line and a newline to the file at path; return None, or why it failed.

    The file is made with mode 0o644 when it is missing. A write that takes only part of
    the line counts as a failure, because the rest would land after another tool's line.
    """
    data = f"{line}\n".encode("utf-8")
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            if os.write(descriptor, data) != len(data):
                return "the line was written only in part"
        finally:
            os.close(descriptor)
    except OSError as error:
        return error.strerror or str(error)
    return None


def replace_file(path, text, mode=0o644):
    """Put the text in a temporary file beside path and rename that over path.

    The rename needs write access to the folder only, not to the old file. The name of
    the temporary file starts with a dot, so a tool that lists the folder skips it.
    """
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(name, mode)
        os.replace(name, path)
    except BaseException:
        pathlib.Path(name).unlink(missing_ok=True)
        raise
