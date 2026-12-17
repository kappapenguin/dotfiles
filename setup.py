#!/usr/bin/env python3
"""Thin facade for the cross-platform dotfiles setup CLI (implementation in dotsetup/)."""

import ast
import os
import shutil
import subprocess
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


class _FacadeProxy:
    """Delegate attribute access to the facade globals when the loader skips sys.modules."""

    def __init__(self, namespace):
        object.__setattr__(self, "_namespace", namespace)

    def __getattr__(self, name):
        try:
            return self._namespace[name]
        except KeyError:
            raise AttributeError(name)

    def __setattr__(self, name, value):
        self._namespace[name] = value


def _current_module():
    module = sys.modules.get(__name__)
    if module is not None:
        return module
    try:
        frame = sys._getframe(1)
    except (AttributeError, ValueError):
        frame = None
    while frame is not None:
        candidate = frame.f_locals.get("module")
        if (
            getattr(candidate, "__name__", None) == __name__
            and getattr(candidate, "__dict__", None) is globals()
        ):
            return candidate
        frame = frame.f_back
    return _FacadeProxy(globals())


IS_WINDOWS = sys.platform == "win32"
REPO_ROOT = Path(__file__).resolve().parent
STATE_FILE = REPO_ROOT / ".dotfiles-state.json"
_VALIDATION_CACHE = None
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.modules["_dotfiles_setup"] = _current_module()

from dotsetup import (
    astcheck,
    audit,
    bytesio,
    cli,
    jsonc,
    links,
    local_bench,
    local_mode,
    local_preflight,
    local_server,
    manifests,
    opencode,
    paths,
    registry,
    runtime,
    sync,
    targets,
    toolchain,
    validate,
    validate_docs,
    validate_global,
    validate_repo,
)

_MODULES = (
    astcheck,
    audit,
    bytesio,
    cli,
    jsonc,
    links,
    local_bench,
    local_mode,
    local_preflight,
    local_server,
    manifests,
    opencode,
    paths,
    registry,
    runtime,
    sync,
    targets,
    toolchain,
    validate,
    validate_docs,
    validate_global,
    validate_repo,
)
__all__ = [
    "IS_WINDOWS",
    "REPO_ROOT",
    "STATE_FILE",
    "MODULES",
    "MODULE_MAP",
    "_VALIDATION_CACHE",
    "ast",
    "os",
    "shutil",
    "subprocess",
    "Path",
]
for _module in _MODULES:
    for _name in sorted(vars(_module)):
        if _name.startswith("__"):
            continue
        _value = getattr(_module, _name)
        if isinstance(_value, type(sys)):
            continue
        globals().setdefault(_name, _value)
        if _name not in __all__:
            __all__.append(_name)
del _module, _name, _value
_ = (ast, os, shutil, subprocess)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
