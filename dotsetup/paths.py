"""Platform path helpers and repository file discovery."""

import os
import re
from pathlib import Path

from . import runtime


def get_home_dir() -> Path:
    key = "USERPROFILE" if runtime.is_windows() else "HOME"
    val = os.environ.get(key, "").strip()
    return Path(val) if val else Path.home()


def get_xdg_config_dir(home: Path) -> Path:
    val = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(val) if val else (home / ".config")


def get_nvim_link_path(home: Path):
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg) / "nvim"
    if runtime.is_windows():
        local = os.environ.get("LOCALAPPDATA", "").strip()
        return (Path(local) / "nvim") if local else None
    return home / ".config" / "nvim"


def get_opencode_config_path(home: Path) -> Path:
    return get_xdg_config_dir(home) / "opencode" / "opencode.jsonc"


def get_generated_mode_path(home: Path) -> Path:
    return get_xdg_config_dir(home) / runtime.GENERATED_MODE_REL


def get_generated_local_mode_path(home: Path) -> Path:
    return get_xdg_config_dir(home) / runtime.GENERATED_LOCAL_MODE_REL


def get_generated_local_opencode_config_path(home: Path) -> Path:
    return get_xdg_config_dir(home) / runtime.GENERATED_LOCAL_OPENCODE_REL


def get_gemini_instructions_path(home: Path) -> Path:
    return home / ".gemini" / "GEMINI.md"


def get_gemini_settings_path(home: Path) -> Path:
    return home / ".gemini" / "settings.json"


def get_gemini_mcp_config_path(home: Path) -> Path:
    return home / ".gemini" / "config" / "mcp_config.json"


def get_claude_instructions_path(home: Path) -> Path:
    return home / ".claude" / "CLAUDE.md"


def get_claude_settings_path(home: Path) -> Path:
    return home / ".claude" / "settings.json"


def to_slash(path) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def repo_rel(path) -> str:
    root = runtime.repo_root()
    return (
        to_slash(path.relative_to(root)) if is_subpath(path, root) else to_slash(path)
    )


def strip_win_prefix(s: str) -> str:
    if s.startswith("\\\\?\\UNC\\"):
        return "\\\\" + s[8:]
    return s[4:] if s.startswith("\\\\?\\") else s


def normalize_path(path) -> str:
    s = strip_win_prefix(str(path))
    if runtime.is_windows():
        return os.path.normcase(os.path.realpath(s))
    return os.path.realpath(s)


def _path_cmp(text: str) -> str:
    """Case-fold slash-normalized paths on case-insensitive platforms."""
    return text.lower() if runtime.is_windows() else text


def is_subpath(child: Path, parent: Path) -> bool:
    try:
        p_norm = normalize_path(parent)
        return os.path.commonpath([normalize_path(child), p_norm]) == p_norm
    except ValueError:
        return False


def is_linked_git_worktree(repo_root: Path = None) -> bool:
    root = repo_root if repo_root is not None else runtime.repo_root()
    dot_git = root / ".git"
    if not dot_git.is_file():
        return False
    try:
        with open(dot_git, "r", encoding="utf-8", errors="replace") as f:
            first_line = f.readline()
    except OSError:
        return False
    m = re.match(r"(?i)^gitdir:\s*(.+)$", first_line.strip())
    if not m:
        return False
    gitdir = to_slash(m.group(1).strip()).rstrip("/")
    return bool(re.search(r"(?:^|/)worktrees/[^/]+$", gitdir))


def resolve_user_path(raw: str, home: Path = None) -> Path:
    base_home = Path(home) if home is not None else runtime.core().get_home_dir()
    if raw == "~":
        return base_home
    if raw.startswith(("~/", "~\\")):
        return base_home / raw[2:]
    return Path(raw)


LOCAL_UNTRACKED_DIRS = frozenset({".handoff", ".reports", ".secrets"})


def _is_excluded_repo_file(path: Path) -> bool:
    if path == runtime.state_file():
        return True
    if re.search(r"\.bak($|\.)", path.name):
        return True
    if path.name.endswith((".pyc", ".tmp")):
        return True
    if any(part.lower() in LOCAL_UNTRACKED_DIRS for part in path.parts):
        return True
    return path.name in {".DS_Store", "Thumbs.db"}


def _filter_git_files(root, files, run_git):
    if not any(p.is_symlink() for p in files):
        return files
    tracked_res = run_git(
        ["-c", "core.quotepath=false", "ls-files", "-z", "--cached"],
        capture_output=True,
    )
    tracked = set()
    if tracked_res is not None and tracked_res.returncode == 0:
        tracked = {
            root / raw.decode("utf-8", errors="surrogateescape")
            for raw in tracked_res.stdout.split(b"\x00")
            if raw
        }
    return [p for p in files if (not p.is_symlink()) or p in tracked]


def _walk_repo_files(root):
    ignored_dirs = {
        ".git",
        *LOCAL_UNTRACKED_DIRS,
        "__pycache__",
        ".ruff_cache",
        "tmp",
        "logs",
        ".venv",
        "venv",
    }
    found = []
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in ignored_dirs)
        for fn in sorted(files):
            candidate = Path(dirpath) / fn
            if candidate.is_symlink() or _is_excluded_repo_file(candidate):
                continue
            found.append(candidate)
    return sorted(found)


def get_repo_files() -> list:
    root = runtime.repo_root()
    run_git = runtime.core()._run_git
    res = run_git(
        [
            "-c",
            "core.quotepath=false",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
        ],
        capture_output=True,
    )
    if res is not None and res.returncode == 0:
        files = []
        for raw_rel in res.stdout.split(b"\x00"):
            if not raw_rel:
                continue
            p = root / raw_rel.decode("utf-8", errors="surrogateescape")
            if p.is_file() and not _is_excluded_repo_file(p):
                files.append(p)
        return sorted(set(_filter_git_files(root, files, run_git)))
    return _walk_repo_files(root)


def _shell_files(repo_files: list) -> list:
    hooks_dir = runtime.repo_root() / ".githooks"
    return [
        p
        for p in repo_files
        if (p == runtime.repo_root() / "setup")
        or (p.suffix.lower() == ".sh")
        or (p.parent == hooks_dir and p.suffix == "")
    ]
