"""External tool discovery (git, shells, stylua) and git invocation."""

import os
import re
from pathlib import Path

from . import runtime


def _which_cached(name: str):
    cache = runtime.validation_cache()
    shutil = runtime.shutil_mod()
    if cache is None:
        return shutil.which(name)
    if name not in cache["which"]:
        cache["which"][name] = shutil.which(name)
    return cache["which"][name]


def _which_git():
    return _which_cached("git")


def _find_git_shell(name: str):
    if not runtime.is_windows():
        return runtime.shutil_mod().which(name)
    candidates = []
    git_exe = _which_git()
    if git_exe:
        git_root = Path(git_exe).resolve().parent.parent
        candidates.extend(
            [git_root / "bin" / f"{name}.exe", git_root / "usr" / "bin" / f"{name}.exe"]
        )
    candidates.append(Path(rf"C:\Program Files\Git\bin\{name}.exe"))
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def _find_stylua():
    exe = _which_cached("stylua")
    if exe:
        return exe
    candidates = []
    data = os.environ.get("XDG_DATA_HOME", "").strip()
    if runtime.is_windows():
        if data:
            for root_name in ("nvim-data", "nvim"):
                bin_dir = Path(data) / root_name / "mason" / "bin"
                candidates.extend([bin_dir / "stylua.exe", bin_dir / "stylua.cmd"])
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            bin_dir = Path(local) / "nvim-data" / "mason" / "bin"
            candidates.extend([bin_dir / "stylua.exe", bin_dir / "stylua.cmd"])
    else:
        base = (
            Path(data) if data else (runtime.core().get_home_dir() / ".local" / "share")
        )
        candidates.append(base / "nvim" / "mason" / "bin" / "stylua")
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def find_posix_bash():
    found = _find_git_shell("bash")
    if found or not runtime.is_windows():
        return found
    path_bash = runtime.shutil_mod().which("bash")
    return (
        path_bash
        if (
            path_bash
            and not re.search(
                r"[\\/]Windows[\\/]system32[\\/]bash\.exe$", path_bash, re.IGNORECASE
            )
        )
        else None
    )


def find_posix_sh():
    return _find_git_shell("sh") or find_posix_bash()


def _run_git(args: list, **kwargs):
    git_exe = _which_git()
    root = runtime.repo_root()
    if not (root / ".git").exists() or not git_exe:
        return None
    if kwargs.get("text") and "encoding" not in kwargs:
        kwargs["encoding"] = "utf-8"
        kwargs.setdefault("errors", "replace")
    return runtime.subprocess_mod().run([git_exe, "-C", str(root), *args], **kwargs)
