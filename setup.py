#!/usr/bin/env python3
"""Single-file cross-platform dotfiles setup, sync, update, and validation CLI."""

import ast
import copy
import datetime
import errno
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tokenize
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

IS_WINDOWS = sys.platform == "win32"
REPO_ROOT = Path(__file__).resolve().parent
STATE_FILE = REPO_ROOT / ".dotfiles-state.json"
_UNSET = object()
# Per-validation-run cache shared by local and global validators. Caching is
# inactive outside run_validate so sync/apply code and tests always see fresh I/O.
_VALIDATION_CACHE = None

VALID_TRIGGERS = {"always_on", "glob", "model_decision", "manual"}
GENERATED_MODE_REL = Path("dotagents") / "generated" / "opencode-mode.md"
MAX_FILE_BACKUPS = 5
# Validation stages are subprocess/I/O bound; cap workers to keep --validate snappy.
_VALIDATION_WORKERS = max(4, min(8, os.cpu_count() or 4))
MANAGED_BLOCK_START = (
    "<!-- dotagents:start (managed by dotfiles/setup.py; do not edit inside) -->"
)
MANAGED_BLOCK_END = "<!-- dotagents:end -->"
MANAGED_BLOCK_RE = re.compile(
    r"<!--\s*dotagents:start\b.*?-->.*?<!--\s*dotagents:end\s*-->[ \t]*\r?\n?",
    re.DOTALL,
)

JSONC_COMMENT_RE = re.compile(
    r'("(?:\\.|[^"\\])*")|(?://[^\r\n]*|/\*.*?\*/)', re.DOTALL
)
JSONC_COMMA_RE = re.compile(r'("(?:\\.|[^"\\])*")|,(\s*[}\]])', re.DOTALL)
FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MCP_ENV_VAR_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
NEG_TRIGGER_RE = re.compile(r"(?i)\b(don't|do not|never)\s+use\b")
MD_LINK_RE = re.compile(r"\[[^\[\]]*\]\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
README_SKILL_ROW_RE = re.compile(r"(?m)^\|\s*`([a-z0-9]+(?:-[a-z0-9]+)*)`\s*\|")
GENERIC_FORBIDDEN_RE = re.compile(
    r"(?i)(T3 Code|Antigravity|OpenCode|delegate_task|orchestrator_capabilities"
    r"|providerInstanceId|t3_thread_|GEMINI\.md|opencode\.jsonc|session-start\.mjs"
    r"|delegate-opencode|review-batch|\.gemini\b|\.claude\b)"
)
PORTABILITY_PATH_RE = re.compile(
    # Split literals so this pattern does not flag its own source text.
    r"(?:(?i:[A-Za-z]:[/\\]+Users[/\\]+[^\s/\\`\"'<>]+)"
    r"|(?<![A-Za-z0-9._~:/-])/(?:home|"
    r"Users)/[^\s/\\`\"'<>]+"
    r"|(?i:(?<![A-Za-z0-9._~:/-])/(?:mnt/)?[A-Za-z]/"
    r"Users/[^\s/\\`\"'<>]+))"
)
SECRET_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(
        r"(?<![A-Za-z0-9_-])sk-(?:(?:proj|svcacct|ant-[a-z0-9]+)-)?[A-Za-z0-9_-]{20,}"
    ),
    re.compile(r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{16}"),
    re.compile(r"(?<![A-Za-z0-9_])glpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_])gab(?:_|[ors]_)[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"(?<![A-Za-z0-9_-])xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(
        r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    ),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)

BOOL_FLAGS = {
    "--help": "help",
    "-h": "help",
    "--all": "all",
    "-a": "all",
    "--check": "check",
    "--update": "update",
    "-u": "update",
    "--validate": "validate",
    "--test": "test",
    "--skip-global": "skip_global",
    "--allow-worktree": "allow_worktree",
    "--sync-saved": "sync_saved",
    "--skip-hook": "skip_hook",
    "--no-skip-hook": "no_skip_hook",
    "--skip-claude": "skip_claude",
    "--no-skip-claude": "no_skip_claude",
}

CANONICAL_FLAGS = {}
for _flag, _key in BOOL_FLAGS.items():
    if _flag.startswith("--"):
        CANONICAL_FLAGS.setdefault(_key, _flag)
del _flag, _key


# --- Platform path helpers ---


def get_home_dir() -> Path:
    key = "USERPROFILE" if IS_WINDOWS else "HOME"
    val = os.environ.get(key, "").strip()
    return Path(val) if val else Path.home()


def get_xdg_config_dir(home: Path) -> Path:
    val = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(val) if val else (home / ".config")


def get_nvim_link_path(home: Path):
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg) / "nvim"
    if IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "").strip()
        return (Path(local) / "nvim") if local else None
    return home / ".config" / "nvim"


def get_opencode_config_path(home: Path) -> Path:
    return get_xdg_config_dir(home) / "opencode" / "opencode.jsonc"


def get_generated_mode_path(home: Path) -> Path:
    return get_xdg_config_dir(home) / GENERATED_MODE_REL


def get_gemini_instructions_path(home: Path) -> Path:
    return home / ".gemini" / "GEMINI.md"


def get_gemini_settings_path(home: Path) -> Path:
    return home / ".gemini" / "settings.json"


def get_gemini_mcp_config_path(home: Path) -> Path:
    return home / ".gemini" / "config" / "mcp_config.json"


def to_slash(path) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def strip_win_prefix(s: str) -> str:
    if s.startswith("\\\\?\\UNC\\"):
        return "\\\\" + s[8:]
    return s[4:] if s.startswith("\\\\?\\") else s


def normalize_path(path) -> str:
    s = strip_win_prefix(str(path))
    return os.path.normcase(os.path.realpath(s)) if IS_WINDOWS else os.path.realpath(s)


def _path_cmp(text: str) -> str:
    """Case-fold slash-normalized paths on case-insensitive platforms."""
    return text.lower() if IS_WINDOWS else text


def is_subpath(child: Path, parent: Path) -> bool:
    try:
        p_norm = normalize_path(parent)
        return os.path.commonpath([normalize_path(child), p_norm]) == p_norm
    except ValueError:
        return False


def is_linked_git_worktree(repo_root: Path = None) -> bool:
    root = repo_root if repo_root is not None else REPO_ROOT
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


def _which_cached(name: str):
    cache = _VALIDATION_CACHE
    if cache is None:
        return shutil.which(name)
    if name not in cache["which"]:
        cache["which"][name] = shutil.which(name)
    return cache["which"][name]


def _which_git():
    return _which_cached("git")


def _find_git_shell(name: str):
    if not IS_WINDOWS:
        return shutil.which(name)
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
    if IS_WINDOWS:
        if data:
            for root_name in ("nvim-data", "nvim"):
                bin_dir = Path(data) / root_name / "mason" / "bin"
                candidates.extend([bin_dir / "stylua.exe", bin_dir / "stylua.cmd"])
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            bin_dir = Path(local) / "nvim-data" / "mason" / "bin"
            candidates.extend([bin_dir / "stylua.exe", bin_dir / "stylua.cmd"])
    else:
        base = Path(data) if data else (get_home_dir() / ".local" / "share")
        candidates.append(base / "nvim" / "mason" / "bin" / "stylua")
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def find_posix_bash():
    found = _find_git_shell("bash")
    if found or not IS_WINDOWS:
        return found
    path_bash = shutil.which("bash")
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
    if not (REPO_ROOT / ".git").exists() or not git_exe:
        return None
    if kwargs.get("text") and "encoding" not in kwargs:
        kwargs["encoding"] = "utf-8"
        kwargs.setdefault("errors", "replace")
    return subprocess.run([git_exe, "-C", str(REPO_ROOT), *args], **kwargs)


def _is_excluded_repo_file(path: Path) -> bool:
    if path == STATE_FILE:
        return True
    if re.search(r"\.bak($|\.)", path.name):
        return True
    if path.name.endswith((".pyc", ".tmp")):
        return True
    return path.name in {".DS_Store", "Thumbs.db", "HANDOFF.md"}


def get_repo_files() -> list:
    res = _run_git(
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
            p = REPO_ROOT / raw_rel.decode("utf-8", errors="surrogateescape")
            if p.is_file() and not _is_excluded_repo_file(p):
                files.append(p)
        if any(p.is_symlink() for p in files):
            tracked_res = _run_git(
                ["-c", "core.quotepath=false", "ls-files", "-z", "--cached"],
                capture_output=True,
            )
            tracked = set()
            if tracked_res is not None and tracked_res.returncode == 0:
                tracked = {
                    REPO_ROOT / raw.decode("utf-8", errors="surrogateescape")
                    for raw in tracked_res.stdout.split(b"\x00")
                    if raw
                }
            files = [p for p in files if (not p.is_symlink()) or p in tracked]
        return sorted(set(files))

    ignored_dirs = {
        ".git",
        "__pycache__",
        ".ruff_cache",
        "tmp",
        "logs",
        ".venv",
        "venv",
    }
    found = []
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = sorted(d for d in dirs if d not in ignored_dirs)
        for fn in sorted(files):
            candidate = Path(root) / fn
            if candidate.is_symlink() or _is_excluded_repo_file(candidate):
                continue
            found.append(candidate)
    return sorted(found)


def resolve_user_path(raw: str, home: Path = None) -> Path:
    if home is not None and raw.startswith(("~/", "~\\")):
        return home / raw[2:]
    return Path(raw)


# --- Encoding & JSONC helpers ---


def has_bom(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(3) == b"\xef\xbb\xbf"
    except OSError:
        return False


def _is_crlf(raw: bytes) -> bool:
    return (b"\r\n" in raw) and (b"\n" not in raw.replace(b"\r\n", b""))


def _assert_utf8_no_bom_lf(
    raw: bytes,
    assert_true,
    encoding_msg: str,
    lf_msg: str,
    require_utf8: bool = True,
):
    valid = not raw.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff"))
    if valid and require_utf8:
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            valid = False
    assert_true(valid, encoding_msg)
    assert_true(b"\r" not in raw, lf_msg)


def read_utf8(path: Path) -> str:
    cache = _VALIDATION_CACHE
    if cache is None:
        with open(path, "r", encoding="utf-8-sig") as f:
            return f.read()
    cached_text = cache["text"].get(path)
    if cached_text is not None:
        return cached_text
    raw = cache["raw"].get(path)
    if raw is None:
        raw = path.read_bytes()
        cache["raw"][path] = raw
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    cache["text"][path] = text
    return text


def _is_sensitive_config_name(name: str) -> bool:
    return name.startswith("opencode.") or name in (
        "settings.json",
        "mcp_config.json",
    )


def _target_file_mode(path: Path, existing_mode, orig_path: Path = None):
    if _is_sensitive_config_name(path.name) or (
        orig_path is not None and _is_sensitive_config_name(orig_path.name)
    ):
        return (
            ((existing_mode & 0o600) or 0o600) if existing_mode is not None else 0o600
        )
    if existing_mode is None:
        return 0o644
    return existing_mode


def write_utf8_no_bom(path: Path, text: str):
    orig_path = path
    if os.path.islink(path):
        path = Path(os.path.realpath(path))
    existing_mode = None
    if (not IS_WINDOWS) and os.path.exists(path):
        existing_mode = stat.S_IMODE(os.stat(path).st_mode)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = f.name
            f.write(text)
        if not IS_WINDOWS:
            target_mode = _target_file_mode(path, existing_mode, orig_path=orig_path)
            if target_mode is not None:
                os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None and os.path.lexists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _iter_backup_paths(path: Path):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    yield Path(f"{path}.bak.{stamp}")
    suffix = 1
    while True:
        yield Path(f"{path}.bak.{stamp}-{suffix}")
        suffix += 1


def _next_backup_path(path: Path) -> Path:
    candidates = _iter_backup_paths(path)
    bak = next(candidates)
    while os.path.lexists(bak):
        bak = next(candidates)
    return bak


def _backup_sort_key(path: Path):
    try:
        return (path.stat().st_mtime, path.name)
    except OSError:
        return (0.0, path.name)


def _prune_old_backups(path: Path, keep: int):
    backups = [p for p in path.parent.glob(f"{path.name}.bak.*") if p.is_file()]
    for old in sorted(backups, key=_backup_sort_key, reverse=True)[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def backup_file_copy(path: Path) -> Path:
    if not IS_WINDOWS:
        real_path = Path(os.path.realpath(path))
        mode = _target_file_mode(
            real_path,
            stat.S_IMODE(os.stat(path).st_mode),
            orig_path=path,
        )
    else:
        mode = 0o666
    candidates = _iter_backup_paths(path)
    while True:
        bak = next(candidates)
        try:
            fd = os.open(str(bak), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            break
        except FileExistsError:
            continue
    try:
        with os.fdopen(fd, "wb") as dst:
            with open(path, "rb") as src:
                shutil.copyfileobj(src, dst)
        if not IS_WINDOWS:
            os.chmod(bak, mode)
    except Exception:
        try:
            os.unlink(bak)
        except OSError:
            pass
        raise
    return bak


def _json_equal(a, b) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    return a == b


def remove_jsonc_extras(text: str) -> str:
    text = text.lstrip("\ufeff")
    if not text.strip():
        return ""
    no_comments = JSONC_COMMENT_RE.sub(lambda m: m.group(1) or "", text)
    return JSONC_COMMA_RE.sub(
        lambda m: m.group(1) if m.group(1) is not None else m.group(2), no_comments
    )


def _json_object_from_raw(raw: bytes):
    cleaned = remove_jsonc_extras(raw.decode("utf-8-sig"))
    parsed = json.loads(cleaned) if cleaned.strip() else {}
    parsed = {} if parsed is None else parsed
    if not isinstance(parsed, dict):
        raise ValueError("Top-level JSON value must be an object")
    return parsed


def get_json_state(path: Path) -> dict:
    state = {"exists": False, "has_bom": False, "obj": None, "error": ""}
    if not path.is_file():
        return state
    state["exists"] = True
    try:
        raw = path.read_bytes()
        state["has_bom"] = raw.startswith(b"\xef\xbb\xbf")
        state["obj"] = _json_object_from_raw(raw)
    except Exception as exc:
        state["error"] = str(exc)
    return state


def _row(component: str, target, status: str, detail: str):
    """Build a table row: (component, target path, [STATUS], detail)."""
    return (component, str(target), status, detail)


def _write_managed_file(
    component: str,
    path: Path,
    exists: bool,
    text: str,
    create_detail: str,
    update_detail: str,
    error_prefix: str,
    backup: bool = True,
):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        bak_path = backup_file_copy(path) if (backup and exists) else None
        write_utf8_no_bom(path, text)
        _prune_old_backups(path, MAX_FILE_BACKUPS if backup else 0)
        detail = (
            f"{update_detail} ({bak_path.name})"
            if bak_path is not None
            else create_detail
        )
        return _row(component, path, "[UPDATED]", detail)
    except Exception as exc:
        return _row(component, path, "[ERROR]", f"{error_prefix}: {exc}")


def _check_sync_file_status(
    component: str,
    path: Path,
    exists: bool,
    has_bom_flag: bool,
    matches: bool,
    check_only: bool,
    ok_detail: str,
):
    if exists:
        if (not has_bom_flag) and matches:
            return _row(component, path, "[OK]", ok_detail)
        if check_only:
            return _row(
                component,
                path,
                "[PENDING]",
                "Unexpected BOM" if has_bom_flag else "Content differs",
            )
    elif check_only:
        return _row(component, path, "[PENDING]", "File missing")
    return None


def _tighten_json_permissions(component: str, path: Path, check_only: bool, row):
    if IS_WINDOWS or (not _is_sensitive_config_name(path.name)) or row[2] != "[OK]":
        return row
    try:
        existing_mode = stat.S_IMODE(os.stat(path).st_mode)
        target_mode = _target_file_mode(path, existing_mode)
        if existing_mode == target_mode:
            return row
        if check_only:
            return _row(
                component,
                path,
                "[PENDING]",
                f"Would tighten permissions to {target_mode:04o}",
            )
        os.chmod(path, target_mode)
        return _row(
            component,
            path,
            "[UPDATED]",
            f"Permissions tightened to {target_mode:04o}",
        )
    except OSError as exc:
        return _row(
            component,
            path,
            "[ERROR]",
            f"Failed to set permissions: {exc}",
        )


def sync_json_object(
    component: str,
    path: Path,
    desired: dict,
    state: dict,
    check_only: bool,
    ok_detail: str = "Content matches",
    create_detail: str = "Written (UTF-8, no BOM)",
    update_detail: str = "Written (UTF-8, no BOM)",
):
    if state["error"]:
        return _row(
            component,
            path,
            "[ERROR]",
            f"Cannot parse existing JSON: {state['error']}",
        )
    exists = state["exists"]
    row = _check_sync_file_status(
        component,
        path,
        exists,
        state["has_bom"],
        _json_equal(state["obj"], desired),
        check_only,
        ok_detail,
    )
    if row is not None:
        row = _tighten_json_permissions(component, path, check_only, row)
        if not check_only:
            _prune_old_backups(path, MAX_FILE_BACKUPS)
        return row

    try:
        text = json.dumps(desired, indent=2, ensure_ascii=False) + "\n"
    except Exception as exc:
        return _row(component, path, "[ERROR]", f"Failed to write JSON: {exc}")
    return _write_managed_file(
        component,
        path,
        exists,
        text,
        create_detail,
        update_detail,
        "Failed to write JSON",
    )


def sync_text_file(
    component: str,
    path: Path,
    desired_text: str,
    check_only: bool,
    ok_detail: str = "Content matches",
    create_detail: str = "Written (UTF-8, no BOM)",
    update_detail: str = "Written (UTF-8, no BOM)",
    backup: bool = True,
):
    exists = path.is_file()
    if exists:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            return _row(component, path, "[ERROR]", f"Cannot read existing file: {exc}")
        row = _check_sync_file_status(
            component,
            path,
            True,
            raw.startswith(b"\xef\xbb\xbf"),
            raw == desired_text.encode("utf-8"),
            check_only,
            ok_detail,
        )
        if row is not None:
            if not check_only:
                _prune_old_backups(path, MAX_FILE_BACKUPS if backup else 0)
            return row

    elif check_only:
        return _row(component, path, "[PENDING]", "File missing")

    return _write_managed_file(
        component,
        path,
        exists,
        desired_text,
        create_detail,
        update_detail,
        "Failed to write file",
        backup=backup,
    )


# --- Cross-platform link / junction helpers ---


def is_link_or_junction(path: Path) -> bool:
    if os.path.islink(path):
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if is_junc is not None:
        try:
            if is_junc(path):
                return True
        except OSError:
            pass
    if not IS_WINDOWS:
        return False
    try:
        st = os.lstat(path)
        tag = getattr(st, "st_reparse_tag", 0)
        return tag in (
            getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
            getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
        )
    except OSError:
        return False


def get_link_target_normalized(path: Path) -> str:
    try:
        raw = strip_win_prefix(os.readlink(path))
    except OSError:
        return ""
    if not os.path.isabs(raw):
        raw = os.path.join(str(path.parent), raw)
    return normalize_path(raw)


def create_dir_link(target: Path, link_path: Path):
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if IS_WINDOWS:
        import _winapi

        try:
            _winapi.CreateJunction(str(target), str(link_path))
        except OSError as j_exc:
            try:
                os.symlink(str(target), str(link_path), target_is_directory=True)
            except OSError:
                raise j_exc
    else:
        os.symlink(str(target), str(link_path))


def remove_link(link_path: Path):
    if IS_WINDOWS:
        try:
            os.rmdir(link_path)
        except OSError:
            os.unlink(link_path)
    else:
        os.unlink(link_path)


def backup_real_path(link_path: Path) -> Path:
    bak = _next_backup_path(link_path)
    try:
        os.rename(link_path, bak)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            shutil.move(str(link_path), str(bak))
        else:
            raise
    return bak


def _sync_missing_link(
    component: str, link_path: Path, target_path: Path, kind: str, check_only: bool
):
    if check_only:
        return _row(component, link_path, "[PENDING]", f"{kind} missing")
    try:
        create_dir_link(target_path, link_path)
        return _row(component, link_path, "[UPDATED]", f"{kind} -> {target_path}")
    except OSError as exc:
        return _row(
            component,
            link_path,
            "[ERROR]",
            f"Failed to create {kind.lower()}: {exc}",
        )


def _create_link_backing_up_path(
    component: str, link_path: Path, target_path: Path, kind: str
):
    bak_path = None
    try:
        bak_path = backup_real_path(link_path)
        create_dir_link(target_path, link_path)
        return _row(
            component,
            link_path,
            "[UPDATED]",
            f"Backed up to {bak_path}; {kind} -> {target_path}",
        )
    except OSError as exc:
        if (
            bak_path is not None
            and os.path.lexists(bak_path)
            and not os.path.lexists(link_path)
        ):
            try:
                os.rename(bak_path, link_path)
                return _row(
                    component,
                    link_path,
                    "[ERROR]",
                    f"Failed to create {kind.lower()} (original restored): {exc}",
                )
            except OSError as rb_exc:
                return _row(
                    component,
                    link_path,
                    "[ERROR]",
                    f"Failed to create {kind.lower()} and rollback failed (backup remains at {bak_path}): {exc}; rollback: {rb_exc}",
                )
        return _row(
            component,
            link_path,
            "[ERROR]",
            f"Failed to back up and create {kind.lower()} (close any open terminal/editor using it): {exc}",
        )


def _restore_raw_link(old_raw: str, link_path: Path):
    if IS_WINDOWS:
        old_clean = strip_win_prefix(old_raw)
        old_path = Path(old_clean)
        if not old_path.is_absolute():
            old_path = (link_path.parent / old_clean).resolve()
        create_dir_link(old_path, link_path)
    else:
        os.symlink(old_raw, str(link_path))


def _replace_link_target(component: str, link_path: Path, target_path: Path, kind: str):
    try:
        old_raw = os.readlink(link_path)
    except OSError:
        old_raw = ""
    try:
        remove_link(link_path)
        create_dir_link(target_path, link_path)
        return _row(component, link_path, "[UPDATED]", f"{kind} -> {target_path}")
    except OSError as exc:
        if old_raw and not os.path.lexists(link_path):
            try:
                _restore_raw_link(old_raw, link_path)
                return _row(
                    component,
                    link_path,
                    "[ERROR]",
                    f"Failed to replace {kind.lower()} (original link restored): {exc}",
                )
            except OSError as rb_exc:
                return _row(
                    component,
                    link_path,
                    "[ERROR]",
                    f"Failed to replace {kind.lower()} and rollback failed: {exc}; rollback: {rb_exc}",
                )
        return _row(
            component,
            link_path,
            "[ERROR]",
            f"Failed to replace {kind.lower()}: {exc}",
        )


def sync_link(component: str, link_path: Path, target_path: Path, check_only: bool):
    kind = "Junction" if IS_WINDOWS else "Symlink"
    if not target_path.is_dir():
        return _row(component, link_path, "[ERROR]", f"Source missing: {target_path}")
    expected = normalize_path(target_path)

    if not os.path.lexists(link_path):
        return _sync_missing_link(component, link_path, target_path, kind, check_only)

    if not is_link_or_junction(link_path):
        if check_only:
            return _row(
                component,
                link_path,
                "[PENDING]",
                "Real directory/file exists; will back up to *.bak.<timestamp> and link",
            )
        return _create_link_backing_up_path(component, link_path, target_path, kind)

    current = get_link_target_normalized(link_path)
    if current == expected:
        return _row(component, link_path, "[OK]", f"{kind} points to target")
    if check_only:
        return _row(
            component,
            link_path,
            "[PENDING]",
            f"{kind} points elsewhere: {current}"
            if current
            else f"{kind} points elsewhere",
        )
    return _replace_link_target(component, link_path, target_path, kind)


# --- Frontmatter, rule loaders & merge helpers ---


def parse_frontmatter(text: str):
    m = FRONTMATTER_RE.match(text)
    return m.group(1) if m else None


def get_frontmatter_value(fm: str, key: str):
    m = re.search(rf"(?m)^{re.escape(key)}:[ \t]*(.*)$", fm)
    if not m:
        return None
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val


def load_dotagents_rule_files(dot_root: Path):
    rules_root = dot_root / ".agents" / "rules"
    if not rules_root.is_dir():
        return [], f"Missing rule directory: {to_slash(rules_root)}"
    files = sorted((p for p in rules_root.rglob("*.md") if p.is_file()), key=to_slash)
    if not files:
        return [], f"No rule files under {to_slash(rules_root)}"
    return files, ""


def _read_always_on_rules(dot_root: Path):
    """Return ([(rel_label, body, path_slash), ...], skipped_paths, error)."""
    cache = _VALIDATION_CACHE
    cache_key = str(dot_root)
    if cache is not None:
        hit = cache["always_on"].get(cache_key)
        if hit is not None:
            rules, skipped, err = hit
            return list(rules), list(skipped), err
    result = _scan_always_on_rules(dot_root)
    if cache is not None:
        cache["always_on"][cache_key] = result
    rules, skipped, err = result
    return list(rules), list(skipped), err


def _scan_always_on_rules(dot_root: Path):
    files, err = load_dotagents_rule_files(dot_root)
    if err:
        return [], [], err
    rules, skipped = [], []
    agents_root = dot_root / ".agents"
    for rfile in files:
        try:
            rtext = read_utf8(rfile)
        except (OSError, UnicodeDecodeError) as exc:
            return [], [], f"Cannot read {to_slash(rfile)}: {exc}"
        fm = parse_frontmatter(rtext)
        if fm is None:
            return [], [], f"Missing YAML frontmatter in {to_slash(rfile)}"
        trigger = get_frontmatter_value(fm, "trigger")
        if trigger not in VALID_TRIGGERS:
            return [], [], f"Invalid trigger '{trigger}' in {to_slash(rfile)}"
        if trigger == "always_on":
            body = FRONTMATTER_RE.sub("", rtext.replace("\r\n", "\n"), count=1).strip()
            if body:
                rel_label = (
                    to_slash(rfile.relative_to(agents_root))
                    if is_subpath(rfile, agents_root)
                    else to_slash(rfile)
                )
                rules.append((rel_label, body, to_slash(rfile)))
        else:
            skipped.append(to_slash(rfile))
    return rules, skipped, ""


def load_opencode_rule_paths(dot_root: Path):
    """Return (always_on_paths, skipped_paths, error)."""
    rules, skipped, err = _read_always_on_rules(dot_root)
    return [path_slash for (_rel, _body, path_slash) in rules], skipped, err


def _is_auto_model(value) -> bool:
    return (
        value is None
        or str(value).strip() == ""
        or str(value).strip().lower() == "auto"
    )


def _validate_models_schema(obj, label: str) -> list:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    errs = []
    allowed_keys = {
        "mode_policy",
        "worker",
        "review",
        "title",
        "fallbacks",
        "forbidden",
    }
    unknown_keys = set(obj) - allowed_keys
    if unknown_keys:
        errs.append(f"{label} has unknown key(s): {', '.join(sorted(unknown_keys))}")
    if (
        "mode_policy" in obj
        and obj["mode_policy"] is not None
        and not isinstance(obj["mode_policy"], str)
    ):
        errs.append(f"{label} 'mode_policy' must be a string")
    for slot in ("worker", "review", "title"):
        if slot not in obj:
            errs.append(f"{label} missing '{slot}'")
            continue
        val = obj.get(slot)
        if not isinstance(val, dict):
            errs.append(f"{label} '{slot}' must be an object")
            continue
        unknown_fields = set(val) - {"provider", "model", "variant"}
        if unknown_fields:
            errs.append(
                f"{label} '{slot}' has unknown field(s): {', '.join(sorted(unknown_fields))}"
            )
        for field in ("provider", "model", "variant"):
            if (
                field in val
                and val[field] is not None
                and not isinstance(val[field], str)
            ):
                errs.append(f"{label} '{slot}.{field}' must be a string or null")
    for list_key in ("fallbacks", "forbidden"):
        if list_key not in obj:
            errs.append(f"{label} missing '{list_key}'")
            continue
        items = obj.get(list_key)
        if not isinstance(items, list):
            errs.append(f"{label} '{list_key}' must be a list")
            continue
        for idx, item in enumerate(items):
            if not isinstance(item, str) or not item.strip():
                errs.append(f"{label} '{list_key}[{idx}]' must be a non-empty string")
                continue
            if list_key == "forbidden":
                try:
                    re.compile(item)
                except re.error as exc:
                    errs.append(
                        f"{label} 'forbidden[{idx}]' is not a valid regex ({item}): {exc}"
                    )
    return errs


def _load_cached_manifest(
    path: Path,
    cache_bucket: str,
    missing_msg: str,
    invalid_prefix: str,
    validate_fn,
):
    cache = _VALIDATION_CACHE
    cache_key = str(path)
    if cache is not None:
        hit = cache[cache_bucket].get(cache_key)
        if hit is not None:
            obj, err = hit
            return (copy.deepcopy(obj), err) if obj is not None else (None, err)
    if not path.is_file():
        result = (None, missing_msg)
    else:
        try:
            obj = json.loads(read_utf8(path))
        except Exception as exc:
            result = (None, f"{invalid_prefix}: {exc}")
        else:
            errs = validate_fn(obj)
            result = (None, "; ".join(errs)) if errs else (obj, "")
    if cache is not None:
        cache[cache_bucket][cache_key] = result
    obj, err = result
    return (copy.deepcopy(obj), err) if obj is not None else (None, err)


def load_dotagents_models(dot_root: Path):
    base_path = dot_root / ".agents" / "models.json"
    return _load_cached_manifest(
        base_path,
        "models",
        f"Missing models manifest: {to_slash(base_path)}",
        f"Invalid JSON in {to_slash(base_path)}",
        lambda obj: _validate_models_schema(obj, "dotagents/.agents/models.json"),
    )


def _validate_str_map(value, label: str) -> list:
    if not isinstance(value, dict):
        return [f"{label} must be an object"]
    errs = []
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip():
            errs.append(f"{label} has an empty key")
            continue
        if not isinstance(item, str) or not item.strip():
            errs.append(f"{label}.{key} must be a non-empty string")
    return errs


def _validate_mcp_schema(obj, label: str) -> list:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    errs = []
    for name, spec in obj.items():
        sp = f"{label} '{name}'"
        if not isinstance(name, str) or not name.strip():
            errs.append(f"{label} has an empty server name")
            continue
        if not isinstance(spec, dict):
            errs.append(f"{sp} must be a JSON object")
            continue
        unknown = set(spec) - {
            "enabled",
            "requires_env",
            "command",
            "args",
            "env",
            "url",
            "headers",
        }
        if unknown:
            errs.append(f"{sp} has unknown key(s): {', '.join(sorted(unknown))}")
        if "enabled" in spec and not isinstance(spec["enabled"], bool):
            errs.append(f"{sp} 'enabled' must be a boolean")
        if "requires_env" in spec:
            req = spec["requires_env"]
            if not isinstance(req, list):
                errs.append(f"{sp} 'requires_env' must be a list")
            else:
                for idx, var in enumerate(req):
                    if not isinstance(var, str) or not var.strip():
                        errs.append(
                            f"{sp} 'requires_env[{idx}]' must be a non-empty string"
                        )
                    elif not MCP_ENV_VAR_RE.match(var):
                        errs.append(
                            f"{sp} 'requires_env[{idx}]' must be an environment variable name"
                        )
        has_cmd, has_url = "command" in spec, "url" in spec
        if has_cmd == has_url:
            errs.append(f"{sp} must define exactly one of 'command' or 'url'")
            continue
        if has_cmd:
            cmd = spec.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                errs.append(f"{sp} 'command' must be a non-empty string")
            if "headers" in spec:
                errs.append(f"{sp} stdio server must not define 'headers'")
            if "args" in spec:
                args = spec["args"]
                if not isinstance(args, list) or any(
                    not isinstance(a, str) for a in args
                ):
                    errs.append(f"{sp} 'args' must be a list of strings")
            if "env" in spec:
                errs.extend(_validate_str_map(spec["env"], f"{sp} 'env'"))
        else:
            url = spec.get("url")
            if not isinstance(url, str) or not url.strip():
                errs.append(f"{sp} 'url' must be a non-empty string")
            for banned in ("args", "env"):
                if banned in spec:
                    errs.append(f"{sp} remote server must not define '{banned}'")
            if "headers" in spec:
                errs.extend(_validate_str_map(spec["headers"], f"{sp} 'headers'"))
    return errs


def load_dotagents_mcp(dot_root: Path):
    path = dot_root / ".agents" / "mcp.json"
    return _load_cached_manifest(
        path,
        "mcp",
        f"Missing MCP manifest: {to_slash(path)}",
        f"Invalid JSON in {to_slash(path)}",
        lambda obj: _validate_mcp_schema(obj, "dotagents/.agents/mcp.json"),
    )


def load_dotagents_defaults(dot_root: Path):
    path = dot_root / ".agents" / "opencode.defaults.json"
    return _load_cached_manifest(
        path,
        "defaults",
        f"Missing defaults manifest: {to_slash(path)}",
        "Invalid JSON",
        lambda obj: (
            []
            if isinstance(obj, dict)
            else ["opencode.defaults.json top-level value must be an object"]
        ),
    )


def _read_windows_user_env() -> dict:
    if not IS_WINDOWS:
        return {}
    out = {}
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, idx)
                    idx += 1
                    if isinstance(name, str) and isinstance(val, str):
                        out[name] = val
                except OSError:
                    break
    except OSError:
        pass
    return out


def _cached_windows_user_env() -> dict:
    cache = _VALIDATION_CACHE
    if cache is None:
        return _read_windows_user_env()
    if cache["win_env"] is _UNSET:
        cache["win_env"] = _read_windows_user_env()
    return cache["win_env"]


def _resolve_active_mcp_servers(mcp_obj: dict, environ: dict = None) -> tuple:
    if environ is None:
        win_env = _cached_windows_user_env()
        lookup = lambda var: (
            os.environ.get(var, "") if var in os.environ else win_env.get(var, "")
        )
    else:
        lookup = lambda var: environ.get(var, "")
    active, managed = {}, []
    for name, spec in (mcp_obj or {}).items():
        managed.append(name)
        if not isinstance(spec, dict):
            continue
        if spec.get("enabled") is False:
            continue
        required = spec.get("requires_env")
        if isinstance(required, list) and any(
            not str(lookup(var) or "").strip() for var in required
        ):
            continue
        active[name] = spec
    return active, managed


def _resolve_stdio_command(cmd: str, args: list):
    resolved_args = list(args or [])
    if IS_WINDOWS and cmd.lower() in ("npx", "npm", "pnpm"):
        return ("cmd.exe", ["/d", "/c", cmd] + resolved_args)
    return (cmd, resolved_args)


def _to_opencode_env_syntax(val: str) -> str:
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", r"{env:\1}", val)


def _format_model_slot_summary(slot, role: str = "worker") -> str:
    if not isinstance(slot, dict) or not slot:
        return "none"
    model = "" if slot.get("model") is None else str(slot.get("model")).strip()
    variant = "" if slot.get("variant") is None else str(slot.get("variant")).strip()
    provider = str(slot.get("provider") or "").strip()
    if _is_auto_model(model):
        role_desc = (
            "best available coding model"
            if role == "worker"
            else "best available review model"
        )
        text = f"auto (resolve the {role_desc} at runtime)"
    else:
        text = f"`{model}`"
    extras = []
    if provider:
        extras.append(f"provider `{provider}`")
    if variant:
        extras.append(f"variant `{variant}`")
    return f"{text} ({', '.join(extras)})" if extras else text


def _build_opencode_mode_text(models) -> str:
    models = models if isinstance(models, dict) else {}
    policy = (
        str(models.get("mode_policy") or "").strip()
        or "Balanced delegation between orchestrator and worker."
    )
    fallbacks = [
        str(m).strip()
        for m in (models.get("fallbacks") or [])
        if m is not None and str(m).strip()
    ]
    forbidden = [
        str(p).strip()
        for p in (models.get("forbidden") or [])
        if p is not None and str(p).strip()
    ]
    lines = [
        "# Generated agent mode",
        "",
        "<!-- Generated by dotfiles/setup.py from dotagents/.agents/models.json. Do not edit. -->",
        "",
        f"- **Mode policy**: {policy}",
        f"- **Worker slot**: {_format_model_slot_summary(models.get('worker'), 'worker')}",
        f"- **Review slot**: {_format_model_slot_summary(models.get('review'), 'review')}",
        f"- **Fallbacks**: {', '.join(f'`{m}`' for m in fallbacks) if fallbacks else 'none'}",
        f"- **Forbidden**: {', '.join(f'`{p}`' for p in forbidden) if forbidden else 'none'}",
        "",
    ]
    return "\n".join(lines)


def _build_managed_instructions_block(dot_root: Path, models: dict) -> tuple:
    rules, _skipped, err = _read_always_on_rules(dot_root)
    if err:
        return "", err
    parts = [body for (_rel, body, _path_slash) in rules if body.strip()]
    parts.append(_build_opencode_mode_text(models).strip())
    inner = "\n\n".join(parts)
    block_text = MANAGED_BLOCK_START + "\n\n" + inner + "\n" + MANAGED_BLOCK_END + "\n"
    return block_text, ""


def _merge_managed_block(existing_text: str, block_text: str) -> str:
    text = existing_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    replacement = block_text.rstrip("\n") + "\n"
    match = MANAGED_BLOCK_RE.search(text)
    if match:
        tail = MANAGED_BLOCK_RE.sub("", text[match.end() :])
        return text[: match.start()] + replacement + tail
    if not text.strip():
        return block_text
    return text.rstrip() + "\n\n" + block_text


def _managed_oc_prefixes(managed_roots: list) -> list:
    prefixes = []
    for root in managed_roots:
        for raw in (to_slash(root), to_slash(os.path.realpath(str(root)))):
            prefix = _path_cmp(raw.rstrip("/")) + "/"
            if prefix not in prefixes:
                prefixes.append(prefix)
    return prefixes


def _merge_oc_instructions(
    oc_desired: dict, desired_instructions: list, managed_roots: list, home: Path = None
) -> list:
    managed_prefixes = _managed_oc_prefixes(managed_roots)
    instructions, seen = [], set()
    for entry in (
        oc_desired.get("instructions")
        if isinstance(oc_desired.get("instructions"), list)
        else []
    ):
        if entry is None:
            continue
        entry_text = str(entry)
        is_user_path = entry_text.startswith(("~/", "~\\")) or os.path.isabs(entry_text)
        resolved_key = None
        if is_user_path:
            user_path = resolve_user_path(entry_text, home)
            resolved_key = _path_cmp(to_slash(user_path))
            real_key = _path_cmp(to_slash(os.path.realpath(str(user_path))))
            if any(
                rk.startswith(pfx)
                for rk in (resolved_key, real_key)
                for pfx in managed_prefixes
            ):
                continue
        ekey = (
            resolved_key
            if resolved_key is not None
            else _path_cmp(entry_text.replace("\\", "/"))
        )
        if ekey not in seen:
            instructions.append(entry_text)
            seen.add(ekey)
    for path in desired_instructions:
        pkey = _path_cmp(to_slash(path))
        if pkey not in seen:
            instructions.append(path)
            seen.add(pkey)
    return instructions


def _merge_oc_defaults(oc_desired: dict, defaults: dict) -> dict:
    """Apply managed defaults; return the mutable agents mapping for model overrides."""
    for key in ("formatter", "tool_output"):
        if key in defaults:
            oc_desired[key] = copy.deepcopy(defaults[key])

    agents = (
        oc_desired.get("agents") if isinstance(oc_desired.get("agents"), dict) else {}
    )
    defaults_agents = defaults.get("agents")
    if isinstance(defaults_agents, dict):
        for k, v in defaults_agents.items():
            agents[k] = copy.deepcopy(v)
    return agents


def _merge_oc_commands(oc_desired: dict, defaults: dict):
    defaults_commands = defaults.get("commands")
    if not isinstance(defaults_commands, dict):
        return
    commands = (
        copy.deepcopy(oc_desired.get("commands"))
        if isinstance(oc_desired.get("commands"), dict)
        else {}
    )
    for k, v in defaults_commands.items():
        commands[k] = copy.deepcopy(v)
    oc_desired["commands"] = commands


def _merge_oc_models(oc_desired: dict, models: dict, agents: dict):
    worker_model = (models.get("worker") or {}).get("model")
    if _is_auto_model(worker_model):
        oc_desired.pop("model", None)
    else:
        oc_desired["model"] = str(worker_model).strip()
    title_model = (models.get("title") or {}).get("model")
    if _is_auto_model(title_model):
        if isinstance(agents.get("title"), dict):
            agents["title"].pop("model", None)
            if not agents["title"]:
                agents.pop("title", None)
    else:
        title_cfg = (
            copy.deepcopy(agents.get("title"))
            if isinstance(agents.get("title"), dict)
            else {}
        )
        title_cfg["model"] = str(title_model).strip()
        agents["title"] = title_cfg


def _merge_oc_mcp(oc_desired: dict, mcp: dict):
    active, managed = _resolve_active_mcp_servers(mcp)
    oc_mcp = (
        copy.deepcopy(oc_desired.get("mcp"))
        if isinstance(oc_desired.get("mcp"), dict)
        else {}
    )
    for name in managed:
        oc_mcp.pop(name, None)
    for name, spec in active.items():
        command = spec.get("command")
        if command is not None:
            exe, full_args = _resolve_stdio_command(
                str(command), spec.get("args") or []
            )
            entry = {"type": "local", "command": [exe] + full_args, "enabled": True}
            env = spec.get("env")
            if isinstance(env, dict) and env:
                entry["environment"] = {
                    k: _to_opencode_env_syntax(str(v)) for k, v in env.items()
                }
        else:
            entry = {
                "type": "remote",
                "url": _to_opencode_env_syntax(str(spec.get("url") or "")),
                "enabled": True,
            }
            headers = spec.get("headers")
            if isinstance(headers, dict) and headers:
                entry["headers"] = {
                    k: _to_opencode_env_syntax(str(v)) for k, v in headers.items()
                }
        oc_mcp[name] = entry
    if oc_mcp:
        oc_desired["mcp"] = oc_mcp
    else:
        oc_desired.pop("mcp", None)


def _merge_opencode_config(
    oc_desired: dict,
    defaults: dict,
    desired_instructions: list,
    managed_roots: list,
    home: Path = None,
    models: dict = None,
    mcp: dict = None,
) -> dict:
    oc_desired = copy.deepcopy(oc_desired)
    oc_desired["instructions"] = _merge_oc_instructions(
        oc_desired, desired_instructions, managed_roots, home
    )
    agents = _merge_oc_defaults(oc_desired, defaults)
    if isinstance(models, dict):
        _merge_oc_models(oc_desired, models, agents)
    if agents:
        oc_desired["agents"] = agents
    elif "agents" in oc_desired:
        oc_desired.pop("agents", None)
    _merge_oc_commands(oc_desired, defaults)
    if isinstance(mcp, dict):
        _merge_oc_mcp(oc_desired, mcp)
    return oc_desired


def _merge_gemini_mcp_base(
    base: dict, mcp_obj: dict, remote_url_key: str, allow_headers: bool
) -> dict:
    merged = copy.deepcopy(base)
    active, managed = _resolve_active_mcp_servers(mcp_obj)
    servers = (
        copy.deepcopy(merged.get("mcpServers"))
        if isinstance(merged.get("mcpServers"), dict)
        else {}
    )
    for name in managed:
        servers.pop(name, None)
    for name, spec in active.items():
        command = spec.get("command")
        if command is not None:
            exe, full_args = _resolve_stdio_command(
                str(command), spec.get("args") or []
            )
            entry = {"command": exe, "args": full_args}
            env = spec.get("env")
            if isinstance(env, dict) and env:
                entry["env"] = copy.deepcopy(env)
            servers[name] = entry
            continue
        headers = spec.get("headers")
        has_headers = isinstance(headers, dict) and bool(headers)
        if has_headers and not allow_headers:
            continue
        entry = {remote_url_key: str(spec.get("url") or "")}
        if has_headers:
            entry["headers"] = copy.deepcopy(headers)
        servers[name] = entry
    if servers:
        merged["mcpServers"] = servers
    else:
        merged.pop("mcpServers", None)
    return merged


def _merge_gemini_settings_mcp(base: dict, mcp_obj: dict) -> dict:
    return _merge_gemini_mcp_base(
        base, mcp_obj, remote_url_key="httpUrl", allow_headers=True
    )


def _merge_gemini_mcp_config(base: dict, mcp_obj: dict) -> dict:
    return _merge_gemini_mcp_base(
        base, mcp_obj, remote_url_key="url", allow_headers=False
    )


# --- Module handlers & declarative registry ---


def _prepare_opencode_sync(
    rows: list,
    dot_root: Path,
    oc_path: Path,
    mode_path: Path,
    models: dict,
    models_err: str,
    mcp: dict,
    mcp_err: str,
):
    if models_err or not isinstance(models, dict):
        detail = models_err or "Model configuration is missing"
        rows.append(_row("Generated agent mode", mode_path, "[ERROR]", detail))
        rows.append(_row("OpenCode instructions", oc_path, "[ERROR]", detail))
        return None
    if mcp_err or not isinstance(mcp, dict):
        detail = mcp_err or "MCP configuration is missing"
        rows.append(_row("OpenCode instructions", oc_path, "[ERROR]", detail))
        return None

    rule_paths, skipped_rules, rule_err = load_opencode_rule_paths(dot_root)
    if rule_err:
        rows.append(_row("OpenCode instructions", oc_path, "[ERROR]", rule_err))
        return None
    if skipped_rules:
        print(
            f"[WARN] Skipping non-always_on rule(s) for OpenCode instructions: {', '.join(skipped_rules)}",
            file=sys.stderr,
        )
    if oc_path.with_suffix(".json").is_file() and not oc_path.is_file():
        print(
            f"[WARN] Existing opencode.json found at {oc_path.with_suffix('.json')}; setup writes opencode.jsonc separately.",
            file=sys.stderr,
        )
    defaults, defaults_err = load_dotagents_defaults(dot_root)
    if defaults_err:
        defaults_path = dot_root / ".agents" / "opencode.defaults.json"
        rows.append(_row("OpenCode defaults", defaults_path, "[ERROR]", defaults_err))
        return None
    oc_state = get_json_state(oc_path)
    if oc_state["error"]:
        rows.append(
            _row(
                "OpenCode instructions",
                oc_path,
                "[ERROR]",
                f"Cannot parse existing JSONC: {oc_state['error']}",
            )
        )
        return None
    return rule_paths, defaults, oc_state


def _sync_opencode_target(
    rows: list,
    home: Path,
    dot_root: Path,
    check_only: bool,
    models: dict = None,
    models_err: str = "",
    mcp: dict = None,
    mcp_err: str = "",
):
    oc_path = get_opencode_config_path(home)
    mode_path = get_generated_mode_path(home)
    prepared = _prepare_opencode_sync(
        rows, dot_root, oc_path, mode_path, models, models_err, mcp, mcp_err
    )
    if prepared is None:
        return
    rule_paths, defaults, oc_state = prepared
    base = (
        copy.deepcopy(oc_state["obj"])
        if oc_state["obj"] is not None
        else {"$schema": "https://opencode.ai/config.json"}
    )
    try:
        oc_desired = _merge_opencode_config(
            base,
            defaults,
            rule_paths + [to_slash(mode_path)],
            [dot_root / ".agents", mode_path.parent],
            home,
            models=models,
            mcp=mcp,
        )
    except Exception as exc:
        rows.append(
            _row(
                "OpenCode instructions",
                oc_path,
                "[ERROR]",
                f"Failed to build JSON: {exc}",
            )
        )
        return
    rows.append(
        sync_text_file(
            "Generated agent mode",
            mode_path,
            _build_opencode_mode_text(models),
            check_only,
            ok_detail="Generated mode is current",
            create_detail="Generated from models.json",
            update_detail="Regenerated from models.json",
            backup=False,
        )
    )
    rows.append(
        sync_json_object(
            "OpenCode instructions",
            oc_path,
            oc_desired,
            oc_state,
            check_only,
            ok_detail="defaults/instructions already current",
            create_detail="Created with defaults, rules, and generated mode",
            update_detail="Updated defaults, rules, and generated mode",
        )
    )


def _gemini_mcp_target_specs(home: Path):
    gemini_dir = home / ".gemini"
    return (
        (
            "Gemini MCP settings",
            get_gemini_settings_path(home),
            gemini_dir,
            _merge_gemini_settings_mcp,
            "Gemini MCP settings 'mcpServers' matches dotagents/.agents/mcp.json",
        ),
        (
            "Gemini global MCP config",
            get_gemini_mcp_config_path(home),
            gemini_dir / "config",
            _merge_gemini_mcp_config,
            "Gemini global MCP config 'mcpServers' matches dotagents/.agents/mcp.json",
        ),
    )


def _sync_gemini_mcp_targets(
    rows: list,
    home: Path,
    check_only: bool,
    mcp: dict = None,
    mcp_err: str = "",
):
    for label, target_path, gate_dir, merge_fn, _match_msg in _gemini_mcp_target_specs(
        home
    ):
        if not (gate_dir.is_dir() or target_path.is_file()):
            continue
        if mcp_err or not isinstance(mcp, dict):
            rows.append(
                _row(
                    label,
                    target_path,
                    "[ERROR]",
                    mcp_err or "MCP configuration is missing",
                )
            )
            continue
        # get_json_state maps an empty/whitespace-only file to {} so 0-byte
        # configs stay valid instead of raising a parse error.
        state = get_json_state(target_path)
        if state["error"]:
            rows.append(
                _row(
                    label,
                    target_path,
                    "[ERROR]",
                    f"Cannot parse existing JSON: {state['error']}",
                )
            )
            continue
        base = copy.deepcopy(state["obj"]) if isinstance(state["obj"], dict) else {}
        rows.append(
            sync_json_object(
                label,
                target_path,
                merge_fn(base, mcp),
                state,
                check_only,
                ok_detail="MCP servers are current",
                create_detail="Created with MCP servers",
                update_detail="Updated MCP servers",
            )
        )


def _sync_gemini_instructions(
    rows: list,
    home: Path,
    dot_root: Path,
    check_only: bool,
    models: dict = None,
    models_err: str = "",
):
    gemini_path = get_gemini_instructions_path(home)
    if not (gemini_path.parent.is_dir() or gemini_path.is_file()):
        return
    label = "Gemini global instructions"
    if models_err or not isinstance(models, dict):
        rows.append(
            _row(
                label,
                gemini_path,
                "[ERROR]",
                models_err or "Model configuration is missing",
            )
        )
        return
    block_text, rule_err = _build_managed_instructions_block(dot_root, models)
    if rule_err:
        rows.append(_row(label, gemini_path, "[ERROR]", rule_err))
        return

    if gemini_path.is_file():
        try:
            desired_text = _merge_managed_block(read_utf8(gemini_path), block_text)
        except (OSError, UnicodeDecodeError) as exc:
            rows.append(
                _row(label, gemini_path, "[ERROR]", f"Cannot read existing file: {exc}")
            )
            return
    else:
        desired_text = block_text
    rows.append(
        sync_text_file(
            label,
            gemini_path,
            desired_text,
            check_only,
            ok_detail="Managed block is current",
            create_detail="Created with managed block",
            update_detail="Updated managed block",
            backup=True,
        )
    )


def sync_dotagents(home: Path, check_only: bool, skip_claude: bool):
    dot_root = REPO_ROOT / "dotagents"
    rows = []
    skills_target = dot_root / ".agents" / "skills"
    models, models_err = load_dotagents_models(dot_root)
    mcp, mcp_err = load_dotagents_mcp(dot_root)

    _sync_opencode_target(
        rows,
        home,
        dot_root,
        check_only,
        models=models,
        models_err=models_err,
        mcp=mcp,
        mcp_err=mcp_err,
    )

    _sync_gemini_instructions(
        rows, home, dot_root, check_only, models=models, models_err=models_err
    )

    _sync_gemini_mcp_targets(rows, home, check_only, mcp=mcp, mcp_err=mcp_err)

    rows.append(
        sync_link(
            "Generic agents skill link",
            home / ".agents" / "skills",
            skills_target,
            check_only,
        )
    )
    if not skip_claude:
        rows.append(
            sync_link(
                "Claude skill link",
                home / ".claude" / "skills",
                skills_target,
                check_only,
            )
        )

    return all(r[2] != "[ERROR]" for r in rows), rows


def _load_validated_json_object(
    path: Path, label: str, assert_true, check_permissions: bool = False
):
    if not path.is_file():
        assert_true(False, f"{label} exists")
        return None
    try:
        raw = path.read_bytes()
    except OSError as exc:
        assert_true(False, f"{label} is readable: {exc}")
        return None
    assert_true(not raw.startswith(b"\xef\xbb\xbf"), f"{label} has no BOM")
    if check_permissions and (not IS_WINDOWS) and _is_sensitive_config_name(path.name):
        mode = stat.S_IMODE(os.stat(path).st_mode)
        assert_true(
            (mode & 0o077) == 0,
            f"{label} has restrictive permissions ({mode:04o})",
        )
    try:
        obj = _json_object_from_raw(raw)
    except Exception:
        assert_true(False, f"{label} parses cleanly")
        return None
    assert_true(True, f"{label} parses cleanly")
    return obj


def _validate_global_json_file(assert_true, label: str, path: Path):
    return _load_validated_json_object(path, label, assert_true, check_permissions=True)


def _validate_generated_mode(
    home: Path, assert_true, models: dict = None, models_err: str = ""
):
    mode_path = get_generated_mode_path(home)
    assert_true(mode_path.is_file(), "Generated agent mode exists")
    if not mode_path.is_file():
        return
    try:
        raw = mode_path.read_bytes()
    except OSError as exc:
        assert_true(False, f"Generated agent mode is readable: {exc}")
        return
    _assert_utf8_no_bom_lf(
        raw,
        assert_true,
        "Generated agent mode has no BOM",
        "Generated agent mode uses LF line endings",
        require_utf8=False,
    )
    text = raw.decode("utf-8", errors="replace")
    if isinstance(models, dict) and not models_err:
        assert_true(
            text == _build_opencode_mode_text(models),
            "Generated agent mode matches resolved models.json",
        )


def _validate_global_links(home: Path, assert_true, saved_opts: dict):
    dot_root = REPO_ROOT / "dotagents"
    skills_exp = normalize_path(dot_root / ".agents" / "skills")
    ag_link = home / ".agents" / "skills"
    assert_true(
        os.path.lexists(ag_link)
        and is_link_or_junction(ag_link)
        and get_link_target_normalized(ag_link) == skills_exp,
        "~/.agents/skills link points to dotagents/.agents/skills",
    )
    cl_link = home / ".claude" / "skills"
    if saved_opts.get("skip_claude"):
        print("[SKIP] ~/.claude/skills check skipped (skip_claude)")
    else:
        assert_true(
            os.path.lexists(cl_link)
            and is_link_or_junction(cl_link)
            and get_link_target_normalized(cl_link) == skills_exp,
            "~/.claude/skills link points to dotagents/.agents/skills",
        )


def _validate_oc_provider_drift(assert_true, oc: dict, oc_path: Path):
    if "provider" in oc or "providers" in oc:
        return
    bak_candidates = sorted(
        [p for p in oc_path.parent.glob(f"{oc_path.name}.bak*") if p.is_file()],
        key=_backup_sort_key,
        reverse=True,
    )
    if not bak_candidates:
        return
    bst = get_json_state(bak_candidates[0])
    if not (bst["obj"] and ("provider" in bst["obj"] or "providers" in bst["obj"])):
        return
    try:
        within_5s = (
            abs(oc_path.stat().st_mtime - bak_candidates[0].stat().st_mtime) <= 5
        )
    except OSError:
        within_5s = False
    if within_5s:
        assert_true(False, "Global opencode.jsonc lost the 'provider'/'providers' key")
    else:
        print(
            f"[WARN] Global opencode.jsonc no longer has 'provider'/'providers' compared to older backup {bak_candidates[0].name}",
            file=sys.stderr,
        )


def _validate_oc_instructions(
    assert_true,
    home: Path,
    oc: dict,
    desired_instructions: list,
    rule_err: str,
    managed_roots: list,
):
    instr = oc.get("instructions")
    norm_set = (
        {_path_cmp(to_slash(x)) for x in instr} if isinstance(instr, list) else set()
    )
    if rule_err:
        assert_true(False, f"OpenCode rules resolve cleanly ({rule_err})")
        has_all = False
    else:
        has_all = all(_path_cmp(p) in norm_set for p in desired_instructions)
    assert_true(
        isinstance(instr, list) and has_all,
        "Global opencode.jsonc instructions include always_on rules and generated mode",
    )
    if not isinstance(instr, list):
        return
    managed_prefixes = _managed_oc_prefixes(managed_roots)
    for raw_i in instr:
        if raw_i is None:
            continue
        s_i = str(raw_i).strip()
        if (
            (not s_i)
            or re.match(r"^https?://", s_i)
            or any(ch in s_i for ch in ("*", "?", "["))
        ):
            continue
        is_user_rel = s_i.startswith(("~/", "~\\"))
        if (not is_user_rel) and (not os.path.isabs(s_i)):
            continue
        user_p = resolve_user_path(s_i, home)
        resolved_slash = _path_cmp(to_slash(user_p))
        real_slash = _path_cmp(to_slash(os.path.realpath(str(user_p))))
        if any(
            rk.startswith(pfx)
            for rk in (resolved_slash, real_slash)
            for pfx in managed_prefixes
        ):
            assert_true(
                user_p.is_file(),
                f"Global opencode.jsonc instruction '{s_i}' exists",
            )
        elif not user_p.is_file():
            print(
                f"[WARN] Non-managed OpenCode instruction path does not exist: {s_i}",
                file=sys.stderr,
            )


def _validate_oc_model_fields(
    assert_true,
    oc: dict,
    defaults: dict,
    expected: dict,
    models: dict = None,
    models_active: bool = False,
):
    if models_active:
        worker_model = (models.get("worker") or {}).get("model")
        worker_auto = _is_auto_model(worker_model)
        assert_true(
            ("model" in oc) == ("model" in expected)
            if worker_auto
            else _json_equal(oc.get("model"), expected.get("model")),
            "Global opencode.jsonc omits 'model' when worker.model is auto"
            if worker_auto
            else "Global opencode.jsonc 'model' matches models.json",
        )
    elif "model" in defaults:
        assert_true(
            _json_equal(oc.get("model"), expected.get("model")),
            "Global opencode.jsonc 'model' matches defaults",
        )
    for key in ("formatter", "tool_output"):
        assert_true(
            _json_equal(oc.get(key), expected.get(key)),
            f"Global opencode.jsonc '{key}' matches defaults",
        )


def _validate_oc_agents(
    assert_true,
    oc: dict,
    defaults: dict,
    expected: dict,
    models: dict = None,
    models_active: bool = False,
):
    oc_agents = oc.get("agents")
    assert_true(
        oc_agents is None or isinstance(oc_agents, dict),
        "Global opencode.jsonc 'agents' is an object when present",
    )
    expected_agents = (
        expected.get("agents") if isinstance(expected.get("agents"), dict) else {}
    )
    defaults_agents = defaults.get("agents")
    if isinstance(defaults_agents, dict):
        for k in defaults_agents:
            if k == "title" and models_active:
                continue
            assert_true(
                isinstance(oc_agents, dict)
                and _json_equal(oc_agents.get(k), expected_agents.get(k)),
                f"Global opencode.jsonc 'agents.{k}' matches defaults",
            )
    if not models_active:
        return
    title_model = (models.get("title") or {}).get("model")
    title_auto = _is_auto_model(title_model)
    actual_title = (
        ((oc_agents or {}).get("title") or {}).get("model")
        if isinstance(oc_agents, dict) and isinstance(oc_agents.get("title"), dict)
        else None
    )
    expected_title = (
        (expected_agents.get("title") or {}).get("model")
        if isinstance(expected_agents.get("title"), dict)
        else None
    )
    assert_true(
        actual_title is None
        if title_auto
        else _json_equal(actual_title, expected_title),
        "Global opencode.jsonc omits 'agents.title.model' when title.model is auto"
        if title_auto
        else "Global opencode.jsonc 'agents.title.model' matches models.json",
    )


def _validate_oc_commands(assert_true, oc: dict, defaults: dict, expected: dict):
    defaults_commands = defaults.get("commands")
    if not isinstance(defaults_commands, dict):
        return
    oc_commands = oc.get("commands")
    assert_true(
        isinstance(oc_commands, dict),
        "Global opencode.jsonc 'commands' is an object",
    )
    expected_commands = (
        expected.get("commands") if isinstance(expected.get("commands"), dict) else {}
    )
    for k in defaults_commands:
        assert_true(
            isinstance(oc_commands, dict)
            and _json_equal(oc_commands.get(k), expected_commands.get(k)),
            f"Global opencode.jsonc 'commands.{k}' matches defaults",
        )


def _validate_oc_defaults(
    assert_true,
    oc: dict,
    defaults: dict,
    expected: dict,
    models: dict = None,
    models_active: bool = False,
):
    _validate_oc_model_fields(
        assert_true, oc, defaults, expected, models=models, models_active=models_active
    )
    _validate_oc_agents(
        assert_true, oc, defaults, expected, models=models, models_active=models_active
    )
    _validate_oc_commands(assert_true, oc, defaults, expected)


def _validate_oc_mcp(assert_true, oc: dict, expected: dict, mcp: dict = None):
    if isinstance(mcp, dict):
        assert_true(
            _json_equal(oc.get("mcp"), expected.get("mcp")),
            "Global opencode.jsonc 'mcp' matches dotagents/.agents/mcp.json",
        )


def _validate_global_opencode(
    home: Path,
    assert_true,
    dot_root: Path,
    models: dict = None,
    models_err: str = "",
    mcp: dict = None,
):
    oc_path = get_opencode_config_path(home)
    oc = _validate_global_json_file(assert_true, "Global opencode.jsonc", oc_path)
    if oc is None:
        return
    _validate_oc_provider_drift(assert_true, oc, oc_path)

    mode_path = get_generated_mode_path(home)
    managed_roots = [dot_root / ".agents", mode_path.parent]
    rule_paths, _skipped, oc_rule_err = load_opencode_rule_paths(dot_root)
    desired_instructions = [] if oc_rule_err else rule_paths + [to_slash(mode_path)]
    _validate_oc_instructions(
        assert_true, home, oc, desired_instructions, oc_rule_err, managed_roots
    )

    defaults, defaults_err = load_dotagents_defaults(dot_root)
    if defaults_err:
        assert_true(
            False,
            f"Could not load opencode.defaults.json for global comparison: {defaults_err}",
        )
        return

    models_active = isinstance(models, dict) and not models_err
    expected = _merge_opencode_config(
        oc,
        defaults,
        desired_instructions,
        managed_roots,
        home,
        models=models if models_active else None,
        mcp=mcp,
    )
    _validate_oc_defaults(
        assert_true,
        oc,
        defaults,
        expected,
        models=models,
        models_active=models_active,
    )
    _validate_oc_mcp(assert_true, oc, expected, mcp)


def _validate_gemini_mcp(home: Path, assert_true, mcp: dict = None, mcp_err: str = ""):
    if mcp_err or not isinstance(mcp, dict):
        return
    for label, target_path, gate_dir, merge_fn, match_msg in _gemini_mcp_target_specs(
        home
    ):
        if not (gate_dir.is_dir() or target_path.is_file()):
            continue
        # Empty files parse as {} and are compared against the merged expectation.
        obj = _validate_global_json_file(assert_true, label, target_path)
        if obj is not None:
            expected = merge_fn(obj, mcp)
            assert_true(
                _json_equal(obj.get("mcpServers"), expected.get("mcpServers")),
                match_msg,
            )


def _validate_gemini_instructions(
    home: Path,
    dot_root: Path,
    assert_true,
    models: dict = None,
    models_err: str = "",
):
    gemini_path = get_gemini_instructions_path(home)
    if not (gemini_path.parent.is_dir() or gemini_path.is_file()):
        return
    assert_true(gemini_path.is_file(), "Gemini global instructions exists")
    if not gemini_path.is_file():
        return
    try:
        raw_gemini = gemini_path.read_bytes()
    except OSError as exc:
        assert_true(False, f"Gemini global instructions is readable: {exc}")
        return
    _assert_utf8_no_bom_lf(
        raw_gemini,
        assert_true,
        "Gemini global instructions has no BOM",
        "Gemini global instructions uses LF line endings",
        require_utf8=False,
    )
    gemini_text = raw_gemini.decode("utf-8", errors="replace")
    if isinstance(models, dict) and not models_err:
        block_text, rule_err = _build_managed_instructions_block(dot_root, models)
        assert_true(
            (not rule_err)
            and (gemini_text == _merge_managed_block(gemini_text, block_text)),
            "Gemini global instructions managed block matches SSOT",
        )


def validate_global_dotagents(home: Path, assert_true, saved_opts: dict = None):
    saved_opts = saved_opts or {}
    dot_root = REPO_ROOT / "dotagents"
    models, models_err = load_dotagents_models(dot_root)
    assert_true(
        not models_err,
        _label_with_detail("Model configuration resolves cleanly", models_err),
    )
    mcp, mcp_err = load_dotagents_mcp(dot_root)
    assert_true(
        not mcp_err,
        _label_with_detail("MCP configuration resolves cleanly", mcp_err),
    )

    _validate_global_links(home, assert_true, saved_opts)
    _validate_generated_mode(home, assert_true, models=models, models_err=models_err)
    _validate_gemini_instructions(
        home, dot_root, assert_true, models=models, models_err=models_err
    )
    _validate_gemini_mcp(home, assert_true, mcp=mcp, mcp_err=mcp_err)
    _validate_global_opencode(
        home,
        assert_true,
        dot_root,
        models=models,
        models_err=models_err,
        mcp=mcp,
    )


def make_dir_link_module(
    name: str, desc: str, source_rel: str, link_resolver, env_hint: str
):
    def _sync(home: Path, check_only: bool, _skip_claude: bool):
        link_path = link_resolver(home)
        if link_path is None:
            return False, [
                (
                    f"{name} config",
                    env_hint,
                    "[ERROR]",
                    f"Target directory environment variable missing ({env_hint})",
                )
            ]
        row = sync_link(f"{name} config", link_path, REPO_ROOT / source_rel, check_only)
        return (row[2] != "[ERROR]"), [row]

    def _validate(home: Path, assert_true, _saved_opts: dict = None):
        link_path = link_resolver(home)
        src = REPO_ROOT / source_rel
        ok = (
            link_path is not None
            and os.path.lexists(link_path)
            and is_link_or_junction(link_path)
            and get_link_target_normalized(link_path) == normalize_path(src)
        )
        assert_true(ok, f"{link_path} link/junction points to {source_rel}")

    return {"name": name, "desc": desc, "sync": _sync, "validate": _validate}


MODULES = [
    {
        "name": "dotagents",
        "desc": "Agent rules, skills, generated mode, and editor defaults",
        "sync": sync_dotagents,
        "validate": validate_global_dotagents,
    },
    make_dir_link_module(
        "nvim",
        "Neovim (LazyVim) configuration",
        "nvim",
        get_nvim_link_path,
        "%LOCALAPPDATA%\\nvim",
    ),
]
MODULE_MAP = {m["name"]: m for m in MODULES}


# --- Validation helpers ---


def _try_read_utf8(path: Path, label: str, assert_true):
    try:
        return read_utf8(path)
    except (OSError, UnicodeDecodeError) as exc:
        assert_true(False, f"{label}: cannot read as UTF-8: {exc}")
        return None


def _strip_md_code(text: str) -> str:
    text = re.sub(r"(?:```.*?```|~~~.*?~~~)", "", text, flags=re.DOTALL)
    return re.sub(r"(`+)[^\r\n]*?\1", "", text)


def _validate_md_links(doc_path: Path, text: str, label: str, assert_true):
    for lm in MD_LINK_RE.finditer(_strip_md_code(text)):
        raw_target = lm.group(1).strip()
        if raw_target.startswith("<") and ">" in raw_target:
            target = raw_target[1 : raw_target.index(">")]
        else:
            parts = raw_target.split()
            target = parts[0] if parts else ""
        target = re.sub(r"#.*$", "", target)
        if (
            target
            and not re.match(r"^(https?://|#|mailto:)", target)
            and not os.path.isabs(target)
        ):
            assert_true(
                (doc_path.parent / unquote(target)).exists(),
                f"{label}: link '{target}' resolves",
            )


def _validate_skills(dot_root: Path, assert_true):
    print("\n== Skills ==")
    skills_dir = dot_root / ".agents" / "skills"
    skill_dirs = (
        sorted([d for d in skills_dir.iterdir() if d.is_dir()], key=lambda d: d.name)
        if skills_dir.is_dir()
        else []
    )
    assert_true(
        len(skill_dirs) > 0,
        f"Found {len(skill_dirs)} skill directories under dotagents/.agents/skills",
    )
    for sdir in skill_dirs:
        sname, sfile, pfx = sdir.name, sdir / "SKILL.md", f"Skill '{sdir.name}'"
        if not sfile.is_file():
            assert_true(False, f"{pfx}: SKILL.md is missing")
            continue
        stext = _try_read_utf8(sfile, pfx, assert_true)
        if stext is None:
            continue
        fm = parse_frontmatter(stext)
        assert_true(fm is not None, f"{pfx}: has YAML frontmatter")
        if fm is None:
            continue
        dname = get_frontmatter_value(fm, "name")
        assert_true(bool(dname and dname.strip()), f"{pfx}: frontmatter name is set")
        if dname and dname.strip():
            assert_true(dname == sname, f"{pfx}: name matches folder")
            assert_true(bool(SKILL_NAME_RE.match(dname)), f"{pfx}: name is kebab-case")
            assert_true(len(dname) <= 64, f"{pfx}: name <= 64 characters")
        desc = get_frontmatter_value(fm, "description")
        assert_true(bool(desc and desc.strip()), f"{pfx}: description is set")
        assert_true(
            (not desc) or len(desc) <= 200, f"{pfx}: description <= 200 characters"
        )
        assert_true(
            bool(desc and NEG_TRIGGER_RE.search(desc)),
            f"{pfx}: description has a negative trigger",
        )
        assert_true(
            _cached_byte_length(sfile) <= 2500, f"{pfx}: SKILL.md <= 2,500 bytes"
        )
        assert_true(len(stext.splitlines()) <= 40, f"{pfx}: SKILL.md <= 40 lines")
        assert_true(
            not GENERIC_FORBIDDEN_RE.search(stext),
            f"{pfx}: no harness-specific terms",
        )
        _validate_md_links(sfile, stext, pfx, assert_true)
    return [d.name for d in skill_dirs]


def _validate_rules(dot_root: Path, assert_true):
    print("\n== Rules ==")
    rule_files, err = load_dotagents_rule_files(dot_root)
    assert_true(not err, err or "Rule files resolve")
    for rfile in rule_files:
        pfx = f"Rule '{to_slash(rfile.relative_to(REPO_ROOT)) if is_subpath(rfile, REPO_ROOT) else to_slash(rfile)}'"
        rtext = _try_read_utf8(rfile, pfx, assert_true)
        if rtext is None:
            continue
        fm = parse_frontmatter(rtext)
        assert_true(fm is not None, f"{pfx}: has YAML frontmatter")
        if fm is not None:
            assert_true(
                get_frontmatter_value(fm, "trigger") in VALID_TRIGGERS,
                f"{pfx}: trigger is valid",
            )
        assert_true(
            not GENERIC_FORBIDDEN_RE.search(rtext),
            f"{pfx}: no harness-specific terms",
        )
        assert_true(len(rtext.splitlines()) <= 25, f"{pfx}: <= 25 lines")
        assert_true(_cached_byte_length(rfile) <= 1800, f"{pfx}: <= 1,800 bytes")


def _validate_dotagents_docs(dot_root: Path, skill_names: list, assert_true):
    print("\n== dotagents docs ==")
    readme_md = dot_root / "README.md"
    assert_true(readme_md.is_file(), "dotagents/README.md exists")
    if readme_md.is_file():
        rtext = _try_read_utf8(readme_md, "dotagents/README.md", assert_true)
        if rtext is not None:
            for sname in skill_names:
                assert_true(
                    f"`{sname}`" in rtext,
                    f"dotagents/README.md documents skill '{sname}'",
                )
            for rm in README_SKILL_ROW_RE.finditer(rtext):
                assert_true(
                    rm.group(1) in skill_names,
                    f"dotagents/README.md skill row '{rm.group(1)}' matches an existing skill",
                )
            rule_files, _err = load_dotagents_rule_files(dot_root)
            for rfile in rule_files:
                rel = to_slash(rfile.relative_to(dot_root / ".agents"))
                assert_true(
                    rel in rtext,
                    f"dotagents/README.md documents {rel}",
                )


def _label_with_detail(label: str, err: str) -> str:
    return f"{label} ({err})" if err else label


def _validate_manifest_absence(agents_dir: Path, assert_true):
    assert_true(
        not (agents_dir / "rules.json").is_file(),
        "No rules.json manifest: rules are scanned from rules/*.md",
    )
    assert_true(
        not (agents_dir / "hooks").exists(),
        "No hooks directory under dotagents/.agents",
    )


def _validate_models_manifest(dot_root: Path, assert_true):
    label = "dotagents/.agents/models.json"
    models_path = dot_root / ".agents" / "models.json"
    assert_true(models_path.is_file(), f"Local models manifest exists: {label}")
    if not models_path.is_file():
        return
    models_obj, models_err = load_dotagents_models(dot_root)
    assert_true(not models_err, _label_with_detail(f"{label} is valid", models_err))
    if models_obj is None:
        return
    text = _build_opencode_mode_text(models_obj)
    assert_true(text.endswith("\n"), "Generated mode ends with LF")
    assert_true("- **Mode policy**:" in text, "Generated mode includes mode policy")


def _validate_mcp_manifest(dot_root: Path, assert_true):
    label = "dotagents/.agents/mcp.json"
    mcp_path = dot_root / ".agents" / "mcp.json"
    assert_true(mcp_path.is_file(), f"Local MCP manifest exists: {label}")
    if not mcp_path.is_file():
        return
    _mcp_obj, mcp_err = load_dotagents_mcp(dot_root)
    assert_true(not mcp_err, _label_with_detail(f"{label} is valid", mcp_err))


def _validate_defaults_manifest(dot_root: Path, assert_true):
    label = "dotagents/.agents/opencode.defaults.json"
    defaults_path = dot_root / ".agents" / "opencode.defaults.json"
    assert_true(defaults_path.is_file(), f"Local defaults exist: {label}")
    if not defaults_path.is_file():
        return
    ddata, derr = load_dotagents_defaults(dot_root)
    if derr:
        assert_true(False, f"{label} is valid JSON: {derr}")
        return
    for k in ("formatter", "tool_output", "commands"):
        assert_true(k in ddata, f"{label} has '{k}'")
    assert_true("policies" not in ddata, f"{label} has no skill deny policies")
    cmds = ddata.get("commands")
    assert_true(isinstance(cmds, dict), f"{label} 'commands' is an object")
    if isinstance(cmds, dict):
        for cname, cval in cmds.items():
            assert_true(
                isinstance(cname, str) and bool(cname.strip()),
                f"{label} command name is non-empty: {cname}",
            )
            assert_true(
                isinstance(cval, dict)
                and isinstance(cval.get("template"), str)
                and bool(cval.get("template").strip()),
                f"{label} command '{cname}' has non-empty 'template'",
            )


def _validate_markdownlint_config(assert_true):
    ml_cfg = REPO_ROOT / "nvim" / ".markdownlint.json"
    assert_true(
        ml_cfg.is_file(), "Neovim markdownlint config exists: nvim/.markdownlint.json"
    )
    if not ml_cfg.is_file():
        return
    try:
        raw = ml_cfg.read_bytes()
        valid = not raw.startswith(b"\xef\xbb\xbf")
        if valid:
            _json_object_from_raw(raw)
    except Exception:
        valid = False
    assert_true(valid, "nvim/.markdownlint.json is valid UTF-8 JSON without BOM")


def _validate_manifests(dot_root: Path, assert_true):
    print("\n== Local manifests ==")
    _validate_manifest_absence(dot_root / ".agents", assert_true)
    _validate_models_manifest(dot_root, assert_true)
    _validate_mcp_manifest(dot_root, assert_true)
    _validate_defaults_manifest(dot_root, assert_true)
    _validate_markdownlint_config(assert_true)


def _has_python310_paren_with(source_text: str) -> bool:
    if not re.search(r"\bwith(?:\s|\\|#[^\r\n]*)*\(", source_text):
        return False
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source_text).readline)
        prev_was_with = False
        in_paren_with = False
        depth = 0
        for tok in tokens:
            if tok.type in (tokenize.NL, tokenize.COMMENT):
                continue
            if not in_paren_with:
                if prev_was_with:
                    prev_was_with = False
                    if tok.type == tokenize.OP and tok.string == "(":
                        in_paren_with = True
                        depth = 1
                        continue
                if tok.type == tokenize.NAME and tok.string == "with":
                    prev_was_with = True
                continue
            if tok.type == tokenize.OP:
                if tok.string in ("(", "[", "{"):
                    depth += 1
                elif tok.string in (")", "]", "}"):
                    depth -= 1
                    if depth == 0:
                        in_paren_with = False
                elif depth == 1 and tok.string == ",":
                    return True
            elif depth == 1 and tok.type == tokenize.NAME and tok.string == "as":
                return True
    except (tokenize.TokenError, IndentationError):
        return False
    return False


def _collect_python_ast_facts(tree):
    imported, loaded = set(), set()
    name_stmt_counts = {}
    seen_defs, dup_defs = set(), []
    top_fn_entries = []
    for stmt in tree.body:
        s_loads = set()
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                nid = node.id
                loaded.add(nid)
                s_loads.add(nid)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    if bound != "_":
                        imported.add(bound)
            elif isinstance(node, ast.ImportFrom) and node.module != "__future__":
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    bound = alias.asname or alias.name
                    if bound != "_":
                        imported.add(bound)
        for nid in s_loads:
            name_stmt_counts[nid] = name_stmt_counts.get(nid, 0) + 1
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if stmt.name in seen_defs:
                dup_defs.append(stmt.name)
            seen_defs.add(stmt.name)
            if isinstance(
                stmt, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) and not stmt.name.startswith("__"):
                top_fn_entries.append((stmt.name, s_loads))
    return imported, loaded, name_stmt_counts, seen_defs, dup_defs, top_fn_entries


def _check_python_import_hygiene(rel: str, imported: set, loaded: set, assert_true):
    unused_imports = sorted(imported - loaded)
    if unused_imports:
        for name in unused_imports:
            assert_true(False, f"{rel}: import '{name}' is used")
    elif imported:
        assert_true(True, f"{rel}: all {len(imported)} imports are used")


def _check_python_dup_defs(rel: str, seen_defs: set, dup_defs: list, assert_true):
    if dup_defs:
        for name in dup_defs:
            assert_true(False, f"{rel}: no duplicate top-level definition '{name}'")
    elif seen_defs:
        assert_true(
            True, f"{rel}: no duplicate top-level definitions ({len(seen_defs)})"
        )


def _check_python_dead_functions(
    rel: str, top_fn_entries: list, name_stmt_counts: dict, assert_true
):
    dead_fns = [
        name
        for name, s_loads in top_fn_entries
        if name_stmt_counts.get(name, 0) - (1 if name in s_loads else 0) <= 0
    ]
    if dead_fns:
        for name in dead_fns:
            if name.startswith("_"):
                assert_true(False, f"{rel}: private helper '{name}' is used")
            else:
                assert_true(False, f"{rel}: function '{name}' is used")
    elif top_fn_entries:
        assert_true(
            True, f"{rel}: all {len(top_fn_entries)} top-level functions are used"
        )


def _check_python_ast_hygiene(pyf: Path, tree, assert_true, source_text: str = ""):
    rel = (
        to_slash(pyf.relative_to(REPO_ROOT))
        if is_subpath(pyf, REPO_ROOT)
        else to_slash(pyf)
    )
    (
        imported,
        loaded,
        name_stmt_counts,
        seen_defs,
        dup_defs,
        top_fn_entries,
    ) = _collect_python_ast_facts(tree)
    _check_python_import_hygiene(rel, imported, loaded, assert_true)
    _check_python_dup_defs(rel, seen_defs, dup_defs, assert_true)
    if source_text:
        if _has_python310_paren_with(source_text):
            assert_true(
                False,
                f"{rel}: Python 3.8 compatibility forbids parenthesized 'with (...)'",
            )
        else:
            assert_true(True, f"{rel}: no Python 3.10+ parenthesized with")
    if pyf.parent.name == "tests":
        return
    _check_python_dead_functions(rel, top_fn_entries, name_stmt_counts, assert_true)


def _validate_doc_file(
    path: Path, label: str, max_lines: int, assert_true, max_bytes: int = None
):
    assert_true(path.is_file(), f"{label} exists")
    if not path.is_file():
        return None
    text = _try_read_utf8(path, label, assert_true)
    if text is None:
        return None
    assert_true(len(text.splitlines()) <= max_lines, f"{label} <= {max_lines} lines")
    if max_bytes is not None:
        assert_true(
            _cached_byte_length(path) <= max_bytes,
            f"{label} <= {max_bytes:,} bytes",
        )
    _validate_md_links(path, text, label, assert_true)
    return text


def _validate_repo_docs_and_structure(assert_true):
    print("\n== Docs & structure ==")
    readme_text = _validate_doc_file(
        REPO_ROOT / "README.md", "README.md", 80, assert_true
    )
    help_text = _help_text()
    known_flags = set(BOOL_FLAGS) | {"--modules"}
    doc_flags = dict.fromkeys(
        fm.group(1)
        for fm in re.finditer(
            r"\./setup\s+(--[a-z0-9-]+)", (readme_text or "") + "\n" + help_text
        )
    )
    for flag in doc_flags:
        assert_true(flag in known_flags, f"Documented flag '{flag}' is known to setup")
    for flag in sorted(f for f in BOOL_FLAGS if f.startswith("--")):
        assert_true(
            flag in (readme_text or "") or flag in help_text,
            f"{flag} is documented in README.md or --help",
        )
    _validate_doc_file(REPO_ROOT / "AGENTS.md", "AGENTS.md", 20, assert_true, 1500)

    for mod in MODULES:
        name = mod["name"]
        mod_dir = REPO_ROOT / name
        assert_true(mod_dir.is_dir(), f"{name}/ directory exists")
        if readme_text is not None:
            assert_true(
                f"`{name}`" in readme_text, f"README.md mentions module '{name}'"
            )
        _validate_doc_file(
            mod_dir / "AGENTS.md", f"{name}/AGENTS.md", 20, assert_true, 1500
        )
        _validate_doc_file(mod_dir / "README.md", f"{name}/README.md", 60, assert_true)

    gitattributes = REPO_ROOT / ".gitattributes"
    assert_true(gitattributes.is_file(), ".gitattributes exists")
    if gitattributes.is_file():
        ga_text = _try_read_utf8(gitattributes, ".gitattributes", assert_true)
        if ga_text is not None:
            for pattern in ("setup", "*.py", ".githooks/*", "*.sh"):
                assert_true(
                    re.search(
                        rf"(?m)^{re.escape(pattern)}\s+text\s+eol=lf\s*$", ga_text
                    )
                    is not None,
                    f".gitattributes defines eol=lf for '{pattern}'",
                )


def _shell_files(repo_files: list) -> list:
    hooks_dir = REPO_ROOT / ".githooks"
    return [
        p
        for p in repo_files
        if (p == REPO_ROOT / "setup")
        or (p.suffix == ".sh")
        or (p.parent == hooks_dir and p.suffix == "")
    ]


def _read_cached_bytes(path: Path, raw_cache: dict):
    if raw_cache is None:
        return path.read_bytes()
    data = raw_cache.get(path)
    if data is None:
        data = path.read_bytes()
        raw_cache[path] = data
    return data


def _cached_byte_length(path: Path) -> int:
    cache = _VALIDATION_CACHE
    if cache is not None:
        return len(_read_cached_bytes(path, cache["raw"]))
    return path.stat().st_size


def _validate_python_files(
    repo_files: list, setup_py: Path, assert_true, raw_cache: dict = None
):
    py_files = [p for p in repo_files if p.suffix == ".py"]
    if setup_py.is_file() and setup_py not in py_files:
        py_files.insert(0, setup_py)
    for pyf in py_files:
        rel_py = to_slash(pyf.relative_to(REPO_ROOT))
        raw_py = _read_cached_bytes(pyf, raw_cache)
        _assert_utf8_no_bom_lf(
            raw_py,
            assert_true,
            f"{rel_py}: UTF-8 without BOM",
            f"{rel_py}: LF line endings (no CR)",
            require_utf8=False,
        )
        try:
            source_py = raw_py.decode("utf-8")
            tree = ast.parse(source_py, filename=str(pyf), feature_version=(3, 8))
            assert_true(True, f"{rel_py}: compiles without syntax errors")
            _check_python_ast_hygiene(pyf, tree, assert_true, source_text=source_py)
        except (SyntaxError, UnicodeDecodeError, ValueError) as exc:
            assert_true(False, f"{rel_py}: syntax/encoding error: {exc}")


def _validate_setup_cmd(assert_true, raw_cache: dict = None):
    setup_cmd = REPO_ROOT / "setup.cmd"
    assert_true(setup_cmd.is_file(), "setup.cmd exists")
    if setup_cmd.is_file():
        raw_cmd = _read_cached_bytes(setup_cmd, raw_cache)
        assert_true(
            not raw_cmd.startswith(b"\xef\xbb\xbf"), "setup.cmd: UTF-8 without BOM"
        )
        assert_true(_is_crlf(raw_cmd), "setup.cmd: CRLF line endings")


def _check_shell_batch(checker: str, items: list, assert_true):
    if len(items) == 1:
        sf, rel = items[0]
        ok = (
            subprocess.run([checker, "-n", str(sf)], capture_output=True).returncode
            == 0
        )
        assert_true(ok, f"{rel}: passes {Path(checker).name} -n")
        return
    # Batch syntax checks in a single shell invocation; report per-file status.
    script = 'for f in "$@"; do if "$0" -n "$f" 2>/dev/null; then printf "OK\\t%s\\n" "$f"; else printf "FAIL\\t%s\\n" "$f"; fi; done'
    res = subprocess.run(
        [checker, "-c", script, checker] + [str(sf) for sf, _ in items],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    statuses = {}
    for line in res.stdout.splitlines():
        if "\t" in line:
            st, path_str = line.split("\t", 1)
            statuses[path_str] = st == "OK"
    for sf, rel in items:
        assert_true(
            statuses.get(str(sf), False),
            f"{rel}: passes {Path(checker).name} -n",
        )


def _validate_shell_files(repo_files: list, assert_true, raw_cache: dict = None):
    sh_exe, bash_exe = find_posix_sh(), find_posix_bash()
    shell_files = _shell_files(repo_files)
    assert_true(len(shell_files) > 0, f"Found {len(shell_files)} shell/hook files")
    shell_batches = {}
    for sf in shell_files:
        rel = to_slash(sf.relative_to(REPO_ROOT))
        raw = _read_cached_bytes(sf, raw_cache)
        _assert_utf8_no_bom_lf(
            raw,
            assert_true,
            f"{rel}: UTF-8 without BOM",
            f"{rel}: LF line endings (no CR)",
            require_utf8=False,
        )
        first_line = (
            raw.splitlines()[0].decode("utf-8", errors="replace") if raw else ""
        )
        checker = (bash_exe or sh_exe) if "bash" in first_line else sh_exe
        if checker:
            shell_batches.setdefault(checker, []).append((sf, rel))
    for checker, items in shell_batches.items():
        _check_shell_batch(checker, items, assert_true)


def _parse_ps1_files(ps1_to_parse: list, ps_exe: str, assert_true):
    env = os.environ.copy()
    env["DOTFILES_PS1_FILES"] = json.dumps([str(pf) for pf, _ in ps1_to_parse])
    cmd = (
        "$files = ConvertFrom-Json $env:DOTFILES_PS1_FILES; "
        "foreach ($f in $files) { "
        "$t=$null;$e=$null;$null=[System.Management.Automation.Language.Parser]::ParseFile($f,[ref]$t,[ref]$e); "
        'Write-Output ((@($e).Count -eq 0).ToString() + "`t" + $f) }'
    )
    res = subprocess.run(
        [ps_exe, "-NoProfile", "-Command", cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    ps_statuses = {}
    for line in res.stdout.splitlines():
        if "\t" in line:
            st, path_str = line.split("\t", 1)
            ps_statuses[path_str] = st.strip().lower() == "true"
    for pf, rel in ps1_to_parse:
        assert_true(
            res.returncode == 0 and ps_statuses.get(str(pf), False),
            f"{rel}: parses without errors",
        )


def _validate_ps1_files(repo_files: list, assert_true, raw_cache: dict = None):
    ps_exe = shutil.which("powershell.exe") if IS_WINDOWS else None
    ps1_files = [p for p in repo_files if p.suffix == ".ps1"]
    ps1_to_parse = []
    for pf in ps1_files:
        rel = to_slash(pf.relative_to(REPO_ROOT))
        raw_ps = _read_cached_bytes(pf, raw_cache)
        assert_true(raw_ps.startswith(b"\xef\xbb\xbf"), f"{rel}: UTF-8 with BOM")
        assert_true(_is_crlf(raw_ps), f"{rel}: CRLF line endings")
        if ps_exe:
            ps1_to_parse.append((pf, rel))
    if ps1_to_parse and ps_exe:
        _parse_ps1_files(ps1_to_parse, ps_exe, assert_true)


def _validate_shell_and_ps1(repo_files: list, assert_true, raw_cache: dict = None):
    _validate_setup_cmd(assert_true, raw_cache=raw_cache)
    _validate_shell_files(repo_files, assert_true, raw_cache=raw_cache)
    _validate_ps1_files(repo_files, assert_true, raw_cache=raw_cache)


LUA_SYNTAX_SCRIPT = (
    "local ok = true "
    "for f in (os.getenv('DOTFILES_LUA_FILES') or ''):gmatch('[^\\r\\n]+') do "
    "local chunk, err = loadfile(f) "
    "if not chunk then ok = false io.stderr:write(tostring(err) .. '\\n') end end "
    "if not ok then os.exit(1) end"
)


def _validate_lua_files(lua_files: list) -> list:
    """Batch Lua syntax checks per interpreter.

    Returns buffered [("assert", ok, msg) | ("print", msg)] events.
    """
    events = []
    if not lua_files:
        return events
    paths = [str(p) for p in lua_files]
    count = len(paths)
    env = os.environ.copy()
    lua_tool = None
    lua_tool_exe = _which_cached("luajit")
    if lua_tool_exe:
        lua_tool = "luajit"
    else:
        lua_tool_exe = _which_cached("nvim")
        if lua_tool_exe:
            lua_tool = "nvim"
        else:
            lua_tool_exe = _which_cached("luac")
            if lua_tool_exe:
                lua_tool = "luac"
    if lua_tool == "luajit":
        env["DOTFILES_LUA_FILES"] = "\n".join(paths)
        res = subprocess.run(
            [lua_tool_exe, "-e", LUA_SYNTAX_SCRIPT], capture_output=True, env=env
        )
        err_text = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        msg = _label_with_detail(
            f"Lua files load cleanly (luajit, {count} files)",
            err_text if res.returncode != 0 else "",
        )
        events.append(("assert", res.returncode == 0, msg))
    elif lua_tool == "nvim":
        env["DOTFILES_LUA_FILES"] = json.dumps(paths)
        cmd = (
            "lua local ok = true; local files = vim.json.decode(vim.env.DOTFILES_LUA_FILES); "
            "for _, f in ipairs(files) do local chunk, err = loadfile(f); "
            "if not chunk then ok = false; vim.api.nvim_err_writeln(tostring(err)) end end; "
            "if not ok then vim.cmd('cquit 1') end"
        )
        res = subprocess.run(
            [lua_tool_exe, "--headless", "-u", "NONE", "-c", cmd, "-c", "qa!"],
            capture_output=True,
            env=env,
        )
        err_text = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        msg = _label_with_detail(
            "Lua files load cleanly (nvim loadfile)",
            err_text if res.returncode != 0 else "",
        )
        events.append(("assert", res.returncode == 0, msg))
    elif lua_tool == "luac":
        res = subprocess.run([lua_tool_exe, "-p", *paths], capture_output=True)
        err_text = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        msg = _label_with_detail(
            f"Lua files parse cleanly (luac -p, {count} files)",
            err_text if res.returncode != 0 else "",
        )
        events.append(("assert", res.returncode == 0, msg))
    else:
        events.append(
            ("print", "[SKIP] Lua syntax check skipped (nvim/luajit/luac not in PATH)")
        )
    return events


def _run_stylua_check(
    lua_files: list, stylua_exe, stylua_cfg: Path, nvim_dir: Path
) -> list:
    if stylua_exe and stylua_cfg.is_file() and nvim_dir.is_dir():
        res = subprocess.run(
            [stylua_exe, "--check", "--config-path", str(stylua_cfg), str(nvim_dir)],
            capture_output=True,
        )
        return [("assert", res.returncode == 0, "nvim Lua files pass stylua --check")]
    if lua_files:
        return [("print", "[SKIP] stylua --check skipped (stylua not in PATH)")]
    return []


def _validate_text_files(repo_files: list, assert_true, raw_cache: dict = None):
    for nf in [
        p
        for p in repo_files
        if p.suffix in {".md", ".json", ".jsonc", ".lua", ".yml", ".yaml", ".toml"}
        or p.name in {".gitignore", ".gitattributes"}
    ]:
        rel = to_slash(nf.relative_to(REPO_ROOT))
        raw_nf = _read_cached_bytes(nf, raw_cache)
        _assert_utf8_no_bom_lf(
            raw_nf,
            assert_true,
            f"{rel}: UTF-8 without BOM",
            f"{rel}: LF line endings (no CR)",
        )
        if nf.suffix == ".json":
            try:
                json.loads(raw_nf.decode("utf-8"))
                assert_true(True, f"{rel}: JSON parses cleanly")
            except ValueError as exc:
                assert_true(False, f"{rel}: JSON syntax error: {exc}")


def _emit_validation_events(events: list, assert_true, printer):
    for item in events:
        if item[0] == "assert":
            assert_true(item[1], item[2])
        else:
            printer(item[1])


def _validate_portability_and_secrets(
    repo_files: list, assert_true, raw_cache: dict = None, printer=print
):
    printer("\n== Portability & secrets ==")
    portable = True
    secrets_clean = True
    for rf in repo_files:
        rel = to_slash(rf.relative_to(REPO_ROOT))
        try:
            raw_rf = _read_cached_bytes(rf, raw_cache)
            if raw_rf.startswith((b"\xff\xfe", b"\xfe\xff")):
                content = raw_rf.decode("utf-16")
            elif b"\x00" in raw_rf:
                continue
            else:
                content = raw_rf.decode("utf-8-sig")
        except Exception as exc:
            assert_true(False, f"Could not read {rel}: {exc}")
            portable = False
            continue
        if PORTABILITY_PATH_RE.search(content):
            assert_true(False, f"Hardcoded machine path in {rel}")
            portable = False
        if any(pat.search(content) for pat in SECRET_PATTERNS):
            assert_true(False, f"Potential secret or token in {rel}")
            secrets_clean = False
    assert_true(portable, f"No hardcoded machine/user paths in {len(repo_files)} files")
    assert_true(secrets_clean, f"No leaked secrets/tokens in {len(repo_files)} files")


def _validate_git_exec_modes(
    repo_files: list, setup_py: Path, assert_true, printer=print
):
    printer("\n== Git executable permissions ==")
    exec_targets = {
        to_slash(p.relative_to(REPO_ROOT)) if is_subpath(p, REPO_ROOT) else to_slash(p)
        for p in _shell_files(repo_files)
    }
    if setup_py.is_file():
        exec_targets.add("setup.py")
    target_list = sorted(exec_targets)
    res = _run_git(
        ["-c", "core.quotepath=false", "ls-files", "-s", "--", *target_list],
        capture_output=True,
        text=True,
    )
    if res is None:
        printer("[SKIP] Git mode check skipped")
        return
    if res.returncode != 0:
        detail = (res.stderr or "").strip() or f"exit code {res.returncode}"
        assert_true(False, f"git ls-files -s failed ({detail})")
        return
    modes = {}
    for line in res.stdout.splitlines():
        if "\t" not in line:
            continue
        meta, rel_path = line.split("\t", 1)
        parts = meta.split()
        if parts:
            modes[rel_path] = parts[0]
    for rel in target_list:
        if rel not in modes:
            printer(f"[SKIP] {rel}: not tracked by git (mode check skipped)")
            continue
        assert_true(modes[rel] == "100755", f"{rel}: git mode is 100755")


def _preload_repo_bytes(repo_files: list) -> dict:
    """Read every repo file once, in parallel, so validation stages share the cache."""
    raw_cache = {}

    def _read_one(path: Path):
        try:
            _read_cached_bytes(path, raw_cache)
        except OSError:
            pass

    if not repo_files:
        return raw_cache
    with ThreadPoolExecutor(max_workers=min(8, len(repo_files))) as pool:
        list(pool.map(_read_one, repo_files))
    return raw_cache


def _begin_validation_cache(repo_files: list) -> dict:
    """Activate read-only per-run validation cache (callers must not mutate files while active)."""
    global _VALIDATION_CACHE
    cache = {
        "raw": _preload_repo_bytes(repo_files),
        "text": {},
        "models": {},
        "mcp": {},
        "defaults": {},
        "always_on": {},
        "which": {},
        "win_env": _UNSET,
    }
    _VALIDATION_CACHE = cache
    return cache


def _end_validation_cache():
    global _VALIDATION_CACHE
    _VALIDATION_CACHE = None


def _validate_encodings_and_git(repo_files: list, assert_true, raw_cache: dict = None):
    print("\n== Scripts & encodings ==")
    setup_py = REPO_ROOT / "setup.py"
    assert_true(setup_py.is_file(), "setup.py exists")
    if raw_cache is None and _VALIDATION_CACHE is not None:
        raw_cache = _VALIDATION_CACHE["raw"]
    elif (
        isinstance(raw_cache, dict)
        and isinstance(raw_cache.get("raw"), dict)
        and "text" in raw_cache
    ):
        raw_cache = raw_cache["raw"]
    if raw_cache is None:
        raw_cache = _preload_repo_bytes(repo_files)

    def _run_buffered(fn):
        events = []

        def _buf_assert(cond: bool, msg: str):
            events.append(("assert", cond, msg))

        def _buf_print(msg: str):
            events.append(("print", msg))

        fn(_buf_assert, _buf_print)
        return events

    lua_files = [p for p in repo_files if p.suffix == ".lua"]
    nvim_dir = REPO_ROOT / "nvim"
    stylua_cfg = nvim_dir / "stylua.toml"
    stylua_exe = _find_stylua()
    stages = [
        lambda a, _p: _validate_python_files(
            repo_files, setup_py, a, raw_cache=raw_cache
        ),
        lambda a, _p: _validate_shell_and_ps1(repo_files, a, raw_cache=raw_cache),
        lambda a, _p: _validate_text_files(repo_files, a, raw_cache=raw_cache),
        lambda a, p: _emit_validation_events(_validate_lua_files(lua_files), a, p),
        lambda a, p: _emit_validation_events(
            _run_stylua_check(lua_files, stylua_exe, stylua_cfg, nvim_dir), a, p
        ),
        lambda a, p: _validate_portability_and_secrets(
            repo_files, a, raw_cache=raw_cache, printer=p
        ),
        lambda a, p: _validate_git_exec_modes(repo_files, setup_py, a, printer=p),
    ]
    with ThreadPoolExecutor(max_workers=min(_VALIDATION_WORKERS, len(stages))) as pool:
        futures = [pool.submit(_run_buffered, st) for st in stages]
        for fut in futures:
            for ev in fut.result():
                if ev[0] == "assert":
                    assert_true(ev[1], ev[2])
                else:
                    print(ev[1])


def run_validate(skip_global: bool) -> int:
    pass_count = fail_count = 0

    def assert_true(cond: bool, msg: str):
        nonlocal pass_count, fail_count
        print(f"[{'PASS' if cond else 'FAIL'}] {msg}")
        if cond:
            pass_count += 1
        else:
            fail_count += 1

    repo_files = get_repo_files()
    val_cache = _begin_validation_cache(repo_files)
    dot_root = REPO_ROOT / "dotagents"
    try:
        skill_names = _validate_skills(dot_root, assert_true)
        _validate_rules(dot_root, assert_true)
        _validate_dotagents_docs(dot_root, skill_names, assert_true)
        _validate_manifests(dot_root, assert_true)
        _validate_repo_docs_and_structure(assert_true)
        _validate_encodings_and_git(repo_files, assert_true, raw_cache=val_cache["raw"])
        val_cache["raw"] = {}

        print("\n== Global wiring ==")
        if skip_global:
            print("[SKIP] Global wiring checks skipped (--skip-global)")
        elif not STATE_FILE.is_file():
            print("[SKIP] .dotfiles-state.json not present yet (run ./setup)")
        else:
            assert_true(not has_bom(STATE_FILE), ".dotfiles-state.json has no BOM")
            found_state, saved_mods, saved_opts = read_saved_state()
            assert_true(found_state, ".dotfiles-state.json has valid modules")
            if saved_opts.get("skip_hook"):
                print("[SKIP] git core.hooksPath check skipped (skip_hook)")
            else:
                hp = _run_git(
                    ["config", "--local", "--get", "core.hooksPath"],
                    capture_output=True,
                    text=True,
                )
                if hp is not None:
                    assert_true(
                        hp.stdout.strip() == ".githooks",
                        "git config --local core.hooksPath is .githooks",
                    )
            home = get_home_dir()
            for mod in saved_mods:
                MODULE_MAP[mod]["validate"](home, assert_true, saved_opts)
    finally:
        _end_validation_cache()

    print(f"\nSummary: {pass_count} passed, {fail_count} failed")
    return 0 if fail_count == 0 else 1


# --- Module selection, state & CLI ---


def resolve_modules(raw_tokens: list) -> list:
    valid_map = {name.lower(): name for name in MODULE_MAP}
    resolved = []
    for raw in raw_tokens:
        for tok in (p.strip() for p in str(raw).split(",") if p.strip()):
            canon = valid_map.get(tok.lower())
            if canon is None:
                raise ValueError(
                    f"Unknown module '{tok}'. Valid modules: {', '.join(MODULE_MAP)}"
                )
            if canon not in resolved:
                resolved.append(canon)
    return resolved


def read_saved_state():
    default_opts = {"skip_claude": False, "skip_hook": False}
    if not STATE_FILE.is_file():
        return False, [], dict(default_opts)
    try:
        data = json.loads(read_utf8(STATE_FILE))
        if not isinstance(data, dict) or "modules" not in data:
            return False, [], dict(default_opts)
        raw = data["modules"]
        if not isinstance(raw, list):
            return False, [], dict(default_opts)
        mods = []
        for item in raw:
            for tok in (p.strip() for p in str(item).split(",") if p.strip()):
                try:
                    for canon in resolve_modules([tok]):
                        if canon not in mods:
                            mods.append(canon)
                except ValueError:
                    print(
                        f"[WARN] Ignoring unknown saved module '{tok}' in {STATE_FILE}",
                        file=sys.stderr,
                    )
        opts = {}
        for key in ("skip_claude", "skip_hook"):
            val = data.get(key, False)
            if isinstance(val, bool):
                opts[key] = val
            else:
                print(
                    f"[WARN] Ignoring non-boolean saved option '{key}' in {STATE_FILE}",
                    file=sys.stderr,
                )
                opts[key] = False
        return (len(mods) > 0), mods, opts
    except Exception as exc:
        print(f"[WARN] Could not read {STATE_FILE}: {exc}", file=sys.stderr)
        return False, [], dict(default_opts)


def write_saved_state(modules: list, skip_claude: bool, skip_hook: bool):
    ordered = [m["name"] for m in MODULES if m["name"] in modules]
    payload = {"modules": ordered}
    if skip_claude:
        payload["skip_claude"] = True
    if skip_hook:
        payload["skip_hook"] = True
    write_utf8_no_bom(
        STATE_FILE, json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    )


def select_modules_interactive(initial: list):
    selected, had_input = set(initial), False
    while True:
        print(f"\nDotfiles setup ({REPO_ROOT})")
        for idx, mod in enumerate(MODULES, start=1):
            mark = "[x]" if mod["name"] in selected else "[ ]"
            print(f"  [{idx}] {mark} {mod['name']:<12} - {mod['desc']}")
        sys.stdout.write(
            f"Select modules (1-{len(MODULES)} to toggle, 'a'=all, 'n'=none, 'q'=quit, Enter=apply): "
        )
        sys.stdout.flush()
        line = sys.stdin.readline()
        if line == "":
            print()
            if had_input and selected:
                break
            if had_input:
                print("No modules selected at EOF; cancelled.")
                return "cancel", []
            print(
                "Interactive input ended immediately (EOF). Use --all or module names.",
                file=sys.stderr,
            )
            return "error", []
        had_input = True
        trimmed = line.strip()
        if not trimmed:
            if selected:
                break
            print("At least one module must be selected (or enter 'q' to cancel).")
            continue
        low = trimmed.lower()
        if low in ("q", "quit"):
            print("Cancelled.")
            return "cancel", []
        if low in ("a", "all"):
            selected = set(MODULE_MAP)
            continue
        if low in ("n", "none"):
            selected.clear()
            continue
        for tok in re.split(r"[\s,]+", trimmed):
            if tok.isdigit() and 1 <= int(tok) <= len(MODULES):
                name = MODULES[int(tok) - 1]["name"]
                selected.symmetric_difference_update({name})
            elif tok:
                print(
                    f"Invalid selection '{tok}'. Enter 1-{len(MODULES)}, 'a', 'n', 'q', or Enter."
                )
    return "apply", [m["name"] for m in MODULES if m["name"] in selected]


def _help_text() -> str:
    lines = [
        "setup - cross-platform dotfiles setup, update, and validation",
        "",
        "Usage:",
        "  ./setup                          Interactive module selection and apply",
        "  ./setup --all                    Apply all modules without prompt (-a)",
        "  ./setup nvim                     Apply specific module(s) by name",
        "  ./setup dotagents nvim           Apply multiple modules",
        "  ./setup --modules dotagents,nvim Apply comma-separated modules (-m)",
        "  ./setup --check                  Check status without making changes (non-zero on pending/error)",
        "  ./setup --sync-saved             Re-apply the saved module selection without prompts",
        "  ./setup --update                 git pull --ff-only and sync saved modules (-u)",
        "  ./setup --validate               Run validation checks (add --skip-global for local only)",
        "  ./setup --test                   Run unit test suite",
        "  ./setup --allow-worktree         Allow applying from a linked git worktree",
        "  ./setup --skip-hook              Do not configure git core.hooksPath",
        "  ./setup --no-skip-hook           Re-enable git core.hooksPath setup",
        "  ./setup --skip-claude            Skip ~/.claude/skills link (dotagents)",
        "  ./setup --no-skip-claude         Re-enable ~/.claude/skills link",
        "  ./setup --help                   Show this help (-h)",
        "",
        "Available modules:",
    ] + [f"  - {m['name']:<12} {m.get('desc', '')}" for m in MODULES]
    return "\n".join(lines)


def show_help():
    print(_help_text())


def print_table(title: str, rows: list):
    print(f"\n{title}\n")
    w_c = max([len("Component")] + [len(r[0]) for r in rows])
    w_t = max([len("Target")] + [len(r[1]) for r in rows])
    w_s = max([len("Status")] + [len(r[2]) for r in rows])
    print(f"{'Component':<{w_c}}  {'Target':<{w_t}}  {'Status':<{w_s}}  Detail")
    print(f"{'-' * w_c}  {'-' * w_t}  {'-' * w_s}  ------")
    for comp, target, status, detail in rows:
        print(f"{comp:<{w_c}}  {target:<{w_t}}  {status:<{w_s}}  {detail}")
    print()


def _parse_cli_args(argv: list):
    opts = {v: False for v in set(BOOL_FLAGS.values())}
    raw_tokens, pos_only, i = [], False, 0
    while i < len(argv):
        arg = argv[i]
        if pos_only:
            raw_tokens.append(arg)
        elif arg == "--":
            pos_only = True
        elif arg in BOOL_FLAGS:
            opts[BOOL_FLAGS[arg]] = True
        elif arg in ("--modules", "-m"):
            if i + 1 >= len(argv):
                print(f"Missing value for {arg}", file=sys.stderr)
                return None, None, 1
            i += 1
            raw_tokens.append(argv[i])
        elif re.match(r"^(--modules|-m)=", arg):
            raw_tokens.append(arg.split("=", 1)[1])
        elif arg.startswith("-"):
            print(f"Unknown option: {arg}", file=sys.stderr)
            show_help()
            return None, None, 1
        else:
            raw_tokens.append(arg)
        i += 1
    return opts, raw_tokens, None


def _validate_cli_flags(opts: dict, raw_tokens: list):
    if opts["skip_claude"] and opts["no_skip_claude"]:
        print("Cannot combine --skip-claude and --no-skip-claude.", file=sys.stderr)
        return 1
    if opts["skip_hook"] and opts["no_skip_hook"]:
        print("Cannot combine --skip-hook and --no-skip-hook.", file=sys.stderr)
        return 1
    if opts["update"] and opts["check"]:
        print("Cannot combine --update and --check.", file=sys.stderr)
        return 1
    if opts["skip_global"] and not opts["validate"]:
        print("--skip-global can only be used with --validate.", file=sys.stderr)
        return 1
    if opts["validate"]:
        if (
            opts["all"]
            or raw_tokens
            or opts["update"]
            or opts["sync_saved"]
            or opts["check"]
            or opts["skip_claude"]
            or opts["no_skip_claude"]
            or opts["skip_hook"]
            or opts["no_skip_hook"]
            or opts["allow_worktree"]
        ):
            print(
                "Cannot combine --validate with setup/update/check/skip flags or module arguments.",
                file=sys.stderr,
            )
            return 1
    if opts["all"] and raw_tokens:
        print("Cannot combine --all and explicit module names.", file=sys.stderr)
        return 1
    if opts["sync_saved"] and (opts["all"] or raw_tokens or opts["update"]):
        print(
            "Cannot combine --sync-saved with --all, module names, or --update.",
            file=sys.stderr,
        )
        return 1
    return None


def _run_update_mode(opts: dict, explicit, raw_tokens: list) -> int:
    env = os.environ.copy()
    env["DOTFILES_SKIP_HOOK"] = "1"
    res = _run_git(["pull", "--ff-only"], env=env)
    if res is None:
        print("git repository or git command not available.", file=sys.stderr)
        return 1
    if res.returncode != 0:
        print(
            f"git pull --ff-only failed (exit {res.returncode}). Resolve conflicts before syncing.",
            file=sys.stderr,
        )
        return 1
    if (not opts["all"]) and (not raw_tokens) and (not STATE_FILE.is_file()):
        print(
            "Pull succeeded, but no saved selection (.dotfiles-state.json) was found. Run ./setup to choose modules."
        )
        return 0
    child_args = [
        CANONICAL_FLAGS[key]
        for key in (
            "skip_claude",
            "no_skip_claude",
            "skip_hook",
            "no_skip_hook",
            "allow_worktree",
        )
        if opts[key]
    ]
    if opts["all"]:
        child_args.append("--all")
    elif explicit:
        child_args.extend(["--", *explicit])
    else:
        child_args.append("--sync-saved")
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "setup.py"), *child_args]
    ).returncode


def _resolve_selection(opts: dict, found_saved: bool, saved: list, explicit):
    if opts["sync_saved"]:
        if not found_saved:
            if STATE_FILE.is_file():
                print(
                    f"Saved state file {STATE_FILE} is invalid or contains no valid modules. Run ./setup to reconfigure.",
                    file=sys.stderr,
                )
                return None, 1
            return None, 0
        return saved, None
    if explicit is not None:
        return explicit, None
    if opts["check"]:
        if (not found_saved) and STATE_FILE.is_file():
            print(
                f"Saved state file {STATE_FILE} is invalid or contains no valid modules. Run ./setup to reconfigure.",
                file=sys.stderr,
            )
            return None, 1
        return (saved if found_saved else list(MODULE_MAP)), None
    action, selected = select_modules_interactive(
        saved if found_saved else list(MODULE_MAP)
    )
    if action != "apply":
        return None, (0 if action == "cancel" else 1)
    return selected, None


def _selection_to_save(
    opts: dict,
    saved: list,
    selected_modules: list,
    succeeded_modules: list,
    all_ok: bool,
    is_full_selection: bool,
    is_explicit_subset: bool,
):
    if opts["sync_saved"]:
        if (
            opts["skip_claude"]
            or opts["no_skip_claude"]
            or opts["skip_hook"]
            or opts["no_skip_hook"]
        ):
            return saved
        return None
    if is_full_selection:
        return (
            selected_modules
            if all_ok
            else [
                m["name"]
                for m in MODULES
                if m["name"] in (set(saved) | set(succeeded_modules))
            ]
        )
    if is_explicit_subset:
        return [
            m["name"]
            for m in MODULES
            if m["name"] in (set(saved) | set(succeeded_modules))
        ]
    return None


def _sync_git_hooks_path(
    opts: dict, effective_skip_hook: bool, succeeded_modules: list
):
    if not effective_skip_hook and succeeded_modules:
        hp = _run_git(
            ["config", "--local", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
        )
        if hp is not None and hp.stdout.strip() != ".githooks":
            res = _run_git(["config", "--local", "core.hooksPath", ".githooks"])
            if res is None or res.returncode != 0:
                print(
                    "[WARN] Failed to configure git core.hooksPath = .githooks",
                    file=sys.stderr,
                )
    elif opts["skip_hook"]:
        hp = _run_git(
            ["config", "--local", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
        )
        if hp is not None and hp.returncode == 0 and hp.stdout.strip() == ".githooks":
            res = _run_git(["config", "--local", "--unset", "core.hooksPath"])
            if res is None or res.returncode != 0:
                print("[WARN] Failed to unset git core.hooksPath", file=sys.stderr)


def _run_test_mode(opts: dict, raw_tokens: list) -> int:
    test_conflicts = [
        flag
        for key, flag in CANONICAL_FLAGS.items()
        if key not in {"help", "test"} and opts[key]
    ]
    if test_conflicts or raw_tokens:
        print(
            f"Cannot combine --test with setup flags or module arguments ({', '.join(test_conflicts) or 'module names'}).",
            file=sys.stderr,
        )
        return 1
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            str(REPO_ROOT / "tests"),
        ]
    ).returncode


def _resolve_explicit_modules(opts: dict, raw_tokens: list):
    if opts["all"]:
        return list(MODULE_MAP), None
    if not raw_tokens:
        return None, None
    try:
        explicit = resolve_modules(raw_tokens)
        if not explicit:
            print("No valid modules specified.", file=sys.stderr)
            return None, 1
        return explicit, None
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return None, 1


def _worktree_guard_error(opts: dict, in_worktree: bool):
    if in_worktree and (not opts["check"]) and (not opts["allow_worktree"]):
        print(
            f"[ERROR] Refusing to apply global links/configs from a linked git worktree ({REPO_ROOT}). Run from the main checkout or pass --allow-worktree.",
            file=sys.stderr,
        )
        return 1
    return None


def _effective_skip_flag(cli_skip: bool, cli_no_skip: bool, saved: bool) -> bool:
    if cli_skip:
        return True
    if cli_no_skip:
        return False
    return saved


def _apply_modules(
    selected_modules: list,
    home: Path,
    check_only: bool,
    effective_skip_claude: bool,
):
    all_rows, all_ok, succeeded_modules = [], True, []
    for mod in selected_modules:
        ok, rows = MODULE_MAP[mod]["sync"](home, check_only, effective_skip_claude)
        all_rows.extend(rows)
        all_ok = all_ok and ok
        if ok:
            succeeded_modules.append(mod)
    return all_rows, all_ok, succeeded_modules


def _finalize_apply(
    opts: dict,
    saved: list,
    selected_modules: list,
    succeeded_modules: list,
    all_ok: bool,
    is_full_selection: bool,
    is_explicit_subset: bool,
    effective_skip_claude: bool,
    effective_skip_hook: bool,
):
    if succeeded_modules:
        to_save = _selection_to_save(
            opts,
            saved,
            selected_modules,
            succeeded_modules,
            all_ok,
            is_full_selection,
            is_explicit_subset,
        )
        if to_save is not None:
            try:
                write_saved_state(to_save, effective_skip_claude, effective_skip_hook)
            except OSError as exc:
                print(
                    f"[ERROR] Failed to write {STATE_FILE}: {exc}",
                    file=sys.stderr,
                )
                all_ok = False
    _sync_git_hooks_path(opts, effective_skip_hook, succeeded_modules)
    return all_ok


def main(argv: list) -> int:
    opts, raw_tokens, parse_err = _parse_cli_args(argv)
    if parse_err is not None:
        return parse_err
    if opts["help"]:
        show_help()
        return 0
    if opts["test"]:
        return _run_test_mode(opts, raw_tokens)
    flag_err = _validate_cli_flags(opts, raw_tokens)
    if flag_err is not None:
        return flag_err
    if opts["validate"]:
        return run_validate(opts["skip_global"])

    explicit, explicit_err = _resolve_explicit_modules(opts, raw_tokens)
    if explicit_err is not None:
        return explicit_err
    in_worktree = is_linked_git_worktree()
    guard_err = _worktree_guard_error(opts, in_worktree)
    if guard_err is not None:
        return guard_err
    if opts["update"]:
        return _run_update_mode(opts, explicit, raw_tokens)
    if in_worktree and (not opts["check"]):
        print(
            f"[WARN] Running setup from a linked git worktree ({REPO_ROOT}); global links and configs will point to this worktree.",
            file=sys.stderr,
        )

    found_saved, saved, saved_opts = read_saved_state()
    effective_skip_claude = _effective_skip_flag(
        opts["skip_claude"], opts["no_skip_claude"], saved_opts["skip_claude"]
    )
    effective_skip_hook = _effective_skip_flag(
        opts["skip_hook"], opts["no_skip_hook"], saved_opts["skip_hook"]
    )
    is_full_selection = opts["all"] or (
        explicit is None and not opts["sync_saved"] and not opts["check"]
    )
    is_explicit_subset = (explicit is not None) and (not opts["all"])
    selected_modules, selection_err = _resolve_selection(
        opts, found_saved, saved, explicit
    )
    if selected_modules is None:
        return selection_err

    home = get_home_dir()
    all_rows, all_ok, succeeded_modules = _apply_modules(
        selected_modules, home, opts["check"], effective_skip_claude
    )
    if not opts["check"]:
        all_ok = _finalize_apply(
            opts,
            saved,
            selected_modules,
            succeeded_modules,
            all_ok,
            is_full_selection,
            is_explicit_subset,
            effective_skip_claude,
            effective_skip_hook,
        )
    print_table(
        f"Dotfiles setup summary ({'check-only' if opts['check'] else 'apply'}) - modules: {', '.join(selected_modules)}",
        all_rows,
    )
    if opts["check"] and any(r[2] == "[PENDING]" for r in all_rows):
        return 1
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
