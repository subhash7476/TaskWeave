"""Compatibility shim: this package was renamed to ``taskweave_mcp``.

``import claude_research_bridge.<module>`` keeps working. Every module of the real package is
registered here under the old name as the *same module object* (not a copy), so attribute
access, ``monkeypatch.setattr("claude_research_bridge.x.y", ...)`` and module state all behave
exactly as they do through ``taskweave_mcp``. New code should import ``taskweave_mcp``.
"""

import importlib
import pkgutil
import sys
import warnings

import taskweave_mcp as _real

warnings.warn(
    "claude_research_bridge has been renamed to taskweave_mcp; import taskweave_mcp instead.",
    DeprecationWarning,
    stacklevel=2,
)

__version__ = _real.__version__


def _alias_submodules() -> None:
    prefix = _real.__name__ + "."
    for info in pkgutil.walk_packages(_real.__path__, prefix=prefix):
        # The command entry point has its own __main__ here (see __main__.py); aliasing the real
        # one would make `python -m claude_research_bridge` run the module from the wrong name.
        if info.name.rsplit(".", 1)[-1] == "__main__":
            continue
        relative = info.name[len(prefix):]
        module = importlib.import_module(info.name)
        sys.modules[__name__ + "." + relative] = module
        if "." not in relative:
            # The import system normally also sets the submodule as an attribute of its parent
            # package; dotted-path lookups such as monkeypatch.setattr("pkg.mod.name", ...) rely on it.
            # (Nested modules already hang off the real subpackage objects that are shared.)
            globals()[relative] = module


_alias_submodules()
