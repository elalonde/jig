"""Load another script of jig's tree as a module, so that two tools share one reader.

jig's tools are scripts without the .py suffix, so a plain import cannot reach them.
Each caller passes the path that it builds from its own __file__, never one worked out
here: a test may link this folder into a tree of doubles, and a path found from this
file would then load the real script in place of the double beside the caller.
"""

import importlib.machinery
import importlib.util
import pathlib
import sys


def load_script(path, name=None):
    """Run the script at path as a fresh module and return it.

    The module is named name, or by default the file name with "-" read as "_", so
    that jig-close becomes jig_close. It is not put in sys.modules: each call runs the
    script again, and a caller that needs one copy keeps the module it got. No byte
    code is written, so that an installed tree stays as it was installed, also when a
    script is run without bin/jig.
    """
    sys.dont_write_bytecode = True
    if name is None:
        name = pathlib.Path(path).name.replace("-", "_")
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module
