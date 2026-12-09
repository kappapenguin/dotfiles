#!/usr/bin/env python3
"""Single-file cross-platform dotfiles setup, sync, update, and validation CLI."""

import ast
import copy
import datetime
import errno
import fnmatch
import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import tokenize
from pathlib import Path
from urllib.parse import unquote

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

IS_WINDOWS = sys.platform == "win32"
REPO_ROOT = Path(__file__).resolve().parent
STATE_FILE = REPO_ROOT / ".dotfiles-state.json"

VALID_TRIGGERS = {"always_on", "glob", "model_decision", "manual"}
GEMINI_MD_START = (
    "<!-- dotagents:start (managed by dotfiles/setup.py; do not edit inside) -->"
)
GEMINI_MD_END = "<!-- dotagents:end -->"

JSONC_COMMENT_RE = re.compile(
    r'("(?:\\.|[^"\\])*")|(?://[^\r\n]*|/\*.*?\*/)', re.DOTALL
)
JSONC_COMMA_RE = re.compile(r'("(?:\\.|[^"\\])*")|,(\s*[}\]])', re.DOTALL)
FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
NEG_TRIGGER_RE = re.compile(r"(?i)\b(don't|do not|never)\s+use\b")
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
RULE_PATH_RE = re.compile(r"(?:^|/)\.agents/rules/(?:common|commander)/[^/]+\.md$")
GEMINI_RULE_OR_SKILL_RE = re.compile(
    r"(?:^|/)\.agents/(?:skills|rules/(?:common|commander))/?$"
)
README_SKILL_ROW_RE = re.compile(r"(?m)^\|\s*`([a-z0-9]+(?:-[a-z0-9]+)*)`\s*\|")
COMMON_FORBIDDEN_RE = re.compile(
    r"(delegate_task|opencode-delegation|providerInstanceId)"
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
    re.compile(r"(?<![A-Za-z0-9_])AKIA[0-9A-Z]{16}"),
    re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)

BOOL_FLAGS = {
    "--help": "help",
    "-h": "help",
    "-Help": "help",
    "-?": "help",
    "--all": "all",
    "-a": "all",
    "-All": "all",
    "--check": "check",
    "-CheckOnly": "check",
    "--update": "update",
    "-u": "update",
    "-Update": "update",
    "--validate": "validate",
    "-Validate": "validate",
    "--test": "test",
    "-Test": "test",
    "--skip-global": "skip_global",
    "-SkipGlobal": "skip_global",
    "-SkipGlobalCheck": "skip_global",
    "--allow-worktree": "allow_worktree",
    "-AllowWorktree": "allow_worktree",
    "--sync-saved": "sync_saved",
    "-SyncSaved": "sync_saved",
    "--skip-hook": "skip_hook",
    "-SkipHook": "skip_hook",
    "--no-skip-hook": "no_skip_hook",
    "-NoSkipHook": "no_skip_hook",
    "--skip-claude": "skip_claude",
    "-SkipClaude": "skip_claude",
    "--no-skip-claude": "no_skip_claude",
    "-NoSkipClaude": "no_skip_claude",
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


def get_dotagents_local_models_path(home: Path) -> Path:
    return get_xdg_config_dir(home) / "dotagents" / "models.local.json"


def to_slash(path) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def strip_win_prefix(s: str) -> str:
    if s.startswith("\\\\?\\UNC\\"):
        return "\\\\" + s[8:]
    return s[4:] if s.startswith("\\\\?\\") else s


def normalize_path(path) -> str:
    s = strip_win_prefix(str(path))
    return os.path.normcase(os.path.realpath(s)) if IS_WINDOWS else os.path.realpath(s)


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


def _find_git_shell(name: str):
    if not IS_WINDOWS:
        return shutil.which(name)
    candidates = []
    git_exe = shutil.which("git")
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
    git_exe = shutil.which("git")
    if not (REPO_ROOT / ".git").exists() or not git_exe:
        return None
    return subprocess.run([git_exe, "-C", str(REPO_ROOT), *args], **kwargs)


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
            if (
                p.is_file()
                and p != STATE_FILE
                and not re.search(r"\.bak($|\.)", p.name)
            ):
                files.append(p)
        return sorted(set(files))

    ignored_dirs = {
        ".git",
        "__pycache__",
        "tmp",
        "logs",
        ".venv",
        "venv",
    }
    return sorted(
        Path(root) / fn
        for root, dirs, files in os.walk(REPO_ROOT)
        for _ in [
            dirs.__setitem__(
                slice(None), sorted(d for d in dirs if d not in ignored_dirs)
            )
        ]
        for fn in sorted(files)
        if (Path(root) / fn) != STATE_FILE
        and not re.search(r"\.bak($|\.)", fn)
        and not fn.endswith((".pyc", ".tmp"))
        and fn not in {".DS_Store", "Thumbs.db", "HANDOFF.md"}
    )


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


def read_utf8(path: Path) -> str:
    with open(path, "r", encoding="utf-8-sig") as f:
        return f.read()


def _target_file_mode(path: Path, existing_mode):
    if path.name.startswith("opencode."):
        return (
            ((existing_mode & 0o600) or 0o600) if existing_mode is not None else 0o600
        )
    return existing_mode


def write_utf8_no_bom(path: Path, text: str):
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
            target_mode = _target_file_mode(path, existing_mode)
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


def backup_file_copy(path: Path) -> Path:
    if not IS_WINDOWS:
        mode = _target_file_mode(path, stat.S_IMODE(os.stat(path).st_mode))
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


def get_json_state(path: Path) -> dict:
    state = {"exists": False, "has_bom": False, "obj": None, "error": ""}
    if not path.is_file():
        return state
    state["exists"] = True
    try:
        raw = path.read_bytes()
        state["has_bom"] = raw.startswith(b"\xef\xbb\xbf")
        cleaned = remove_jsonc_extras(raw.decode("utf-8-sig"))
        parsed = json.loads(cleaned) if cleaned.strip() else {}
        parsed = {} if parsed is None else parsed
        if not isinstance(parsed, dict):
            state["error"] = "Top-level JSON value must be an object"
        else:
            state["obj"] = parsed
    except Exception as exc:
        state["error"] = str(exc)
    return state


def _write_managed_file(
    component: str,
    path: Path,
    exists: bool,
    text: str,
    create_detail: str,
    update_detail: str,
    error_prefix: str,
):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        bak_path = backup_file_copy(path) if exists else None
        write_utf8_no_bom(path, text)
        detail = (
            f"{update_detail} ({bak_path.name})"
            if bak_path is not None
            else create_detail
        )
        return (component, str(path), "[UPDATED]", detail)
    except Exception as exc:
        return (component, str(path), "[ERROR]", f"{error_prefix}: {exc}")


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
            return (component, str(path), "[OK]", ok_detail)
        if check_only:
            return (
                component,
                str(path),
                "[PENDING]",
                "Unexpected BOM" if has_bom_flag else "Content differs",
            )
    elif check_only:
        return (component, str(path), "[PENDING]", "File missing")
    return None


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
        return (
            component,
            str(path),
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
        return row

    try:
        text = json.dumps(desired, indent=2, ensure_ascii=False) + "\n"
        json.loads(text)
    except Exception as exc:
        return (component, str(path), "[ERROR]", f"Failed to write JSON: {exc}")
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
):
    exists = path.is_file()
    if exists:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            return (
                component,
                str(path),
                "[ERROR]",
                f"Cannot read existing file: {exc}",
            )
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
            return row

    elif check_only:
        return (component, str(path), "[PENDING]", "File missing")

    return _write_managed_file(
        component,
        path,
        exists,
        desired_text,
        create_detail,
        update_detail,
        "Failed to write file",
    )


def _sorted_md_files(directory: Path) -> list:
    if not directory.is_dir():
        return []
    return sorted(
        [p for p in directory.iterdir() if p.is_file() and p.suffix == ".md"],
        key=lambda p: p.name,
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


def sync_link(component: str, link_path: Path, target_path: Path, check_only: bool):
    kind = "Junction" if IS_WINDOWS else "Symlink"
    if not target_path.is_dir():
        return (component, str(link_path), "[ERROR]", f"Source missing: {target_path}")
    expected = normalize_path(target_path)

    if not os.path.lexists(link_path):
        if check_only:
            return (component, str(link_path), "[PENDING]", f"{kind} missing")
        try:
            create_dir_link(target_path, link_path)
            return (component, str(link_path), "[UPDATED]", f"{kind} -> {target_path}")
        except OSError as exc:
            return (
                component,
                str(link_path),
                "[ERROR]",
                f"Failed to create {kind.lower()}: {exc}",
            )

    if not is_link_or_junction(link_path):
        if check_only:
            return (
                component,
                str(link_path),
                "[PENDING]",
                "Real directory/file exists; will back up to *.bak.<timestamp> and link",
            )
        bak_path = None
        try:
            bak_path = backup_real_path(link_path)
            create_dir_link(target_path, link_path)
            return (
                component,
                str(link_path),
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
                    return (
                        component,
                        str(link_path),
                        "[ERROR]",
                        f"Failed to create {kind.lower()} (original restored): {exc}",
                    )
                except OSError as rb_exc:
                    return (
                        component,
                        str(link_path),
                        "[ERROR]",
                        f"Failed to create {kind.lower()} and rollback failed (backup remains at {bak_path}): {exc}; rollback: {rb_exc}",
                    )
            return (
                component,
                str(link_path),
                "[ERROR]",
                f"Failed to back up and create {kind.lower()} (close any open terminal/editor using it): {exc}",
            )

    current = get_link_target_normalized(link_path)
    if current == expected:
        return (component, str(link_path), "[OK]", f"{kind} points to target")
    if check_only:
        return (
            component,
            str(link_path),
            "[PENDING]",
            f"{kind} points elsewhere: {current}"
            if current
            else f"{kind} points elsewhere",
        )
    try:
        old_raw = os.readlink(link_path)
    except OSError:
        old_raw = ""
    try:
        remove_link(link_path)
        create_dir_link(target_path, link_path)
        return (component, str(link_path), "[UPDATED]", f"{kind} -> {target_path}")
    except OSError as exc:
        if old_raw and not os.path.lexists(link_path):
            try:
                if IS_WINDOWS:
                    create_dir_link(Path(strip_win_prefix(old_raw)), link_path)
                else:
                    os.symlink(old_raw, str(link_path))
                return (
                    component,
                    str(link_path),
                    "[ERROR]",
                    f"Failed to replace {kind.lower()} (original link restored): {exc}",
                )
            except OSError as rb_exc:
                return (
                    component,
                    str(link_path),
                    "[ERROR]",
                    f"Failed to replace {kind.lower()} and rollback failed: {exc}; rollback: {rb_exc}",
                )
        return (
            component,
            str(link_path),
            "[ERROR]",
            f"Failed to replace {kind.lower()}: {exc}",
        )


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


def strip_frontmatter(text: str) -> str:
    return FRONTMATTER_RE.sub("", text.replace("\r\n", "\n"), count=1).strip()


def load_dotagents_rule_dirs(dot_root: Path):
    rules_json = dot_root / ".agents" / "rules.json"
    if not rules_json.is_file():
        return [], f"Missing {rules_json}"
    try:
        data = json.loads(read_utf8(rules_json))
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list) or not entries:
            return [], f"Invalid or empty entries in {rules_json}"
        dirs = []
        for ent in entries:
            ep = (
                str((ent or {}).get("path", "")).strip()
                if isinstance(ent, dict)
                else ""
            )
            if not ep:
                return [], f"Empty entry path in {rules_json}"
            abs_ent = Path(ep) if os.path.isabs(ep) else (dot_root / ep)
            if not is_subpath(abs_ent, dot_root):
                return [], f"Rule directory '{ep}' escapes dotagents"
            if not abs_ent.is_dir():
                return [], f"Rule directory '{ep}' does not exist"
            dirs.append(to_slash(abs_ent))
        return dirs, ""
    except Exception as exc:
        return [], f"Cannot parse {rules_json}: {exc}"


def load_dotagents_rules(dot_root: Path, rule_dirs: list = None):
    if rule_dirs is None:
        rule_dirs, err = load_dotagents_rule_dirs(dot_root)
        if err:
            return [], [], err
    agents_dir = dot_root / ".agents"
    always_on_rules, conditional_entries = [], []
    for dir_slash in rule_dirs:
        rdir = Path(dir_slash)
        cond_files = []
        for rfile in _sorted_md_files(rdir):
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
                rel_base = agents_dir if is_subpath(rfile, agents_dir) else dot_root
                rel_label = to_slash(rfile.relative_to(rel_base))
                body = strip_frontmatter(rtext)
                if body:
                    always_on_rules.append((rel_label, body))
            else:
                cond_files.append(rfile.name)
        if cond_files:
            conditional_entries.append({"path": dir_slash, "include_only": cond_files})
    return always_on_rules, conditional_entries, ""


def _is_commander_rule_dir(dir_slash: str) -> bool:
    norm = to_slash(dir_slash).lower()
    return norm.endswith("/rules/commander") or "/rules/commander/" in norm


def load_opencode_common_rules(dot_root: Path, rule_dirs: list = None):
    if rule_dirs is None:
        rule_dirs, err = load_dotagents_rule_dirs(dot_root)
        if err:
            return [], [], err
    rules, skipped_non_always_on = [], []
    for dir_slash in rule_dirs:
        if _is_commander_rule_dir(dir_slash):
            continue
        rdir = Path(dir_slash)
        for rfile in _sorted_md_files(rdir):
            try:
                rtext = read_utf8(rfile)
            except (OSError, UnicodeDecodeError) as exc:
                return [], [], f"Cannot read {to_slash(rfile)}: {exc}"
            fm = parse_frontmatter(rtext)
            if fm is not None and get_frontmatter_value(fm, "trigger") == "always_on":
                rules.append(to_slash(rfile))
            else:
                skipped_non_always_on.append(to_slash(rfile))
    return rules, skipped_non_always_on, ""


MODEL_PLACEHOLDER_RE = re.compile(r"\{\{([a-z0-9_.-]+)\}\}")


def _is_auto_model(value) -> bool:
    return (
        value is None
        or str(value).strip() == ""
        or str(value).strip().lower() == "auto"
    )


VALID_AUDIT_MODES = {"full", "start-only", "none"}


def _validate_models_schema(obj, label: str, require_slots: bool = True) -> list:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    errs = []
    if "extends" in obj:
        if not isinstance(obj["extends"], str) or not obj["extends"].strip():
            errs.append(f"{label} 'extends' must be a non-empty string")
    if "audit" in obj and obj["audit"] is not None:
        if (
            not isinstance(obj["audit"], str)
            or obj["audit"].strip() not in VALID_AUDIT_MODES
        ):
            errs.append(
                f"{label} 'audit' must be one of {', '.join(sorted(VALID_AUDIT_MODES))}"
            )
    for text_key in ("description", "mode_policy", "verify"):
        if (
            text_key in obj
            and obj[text_key] is not None
            and not isinstance(obj[text_key], str)
        ):
            errs.append(f"{label} '{text_key}' must be a string")
    if "runtime" in obj and obj["runtime"] is not None:
        rt = obj.get("runtime")
        if not isinstance(rt, dict):
            errs.append(f"{label} 'runtime' must be an object or null")
        else:
            for field in ("health_url", "start_cmd"):
                if (
                    field in rt
                    and rt[field] is not None
                    and not isinstance(rt[field], str)
                ):
                    errs.append(f"{label} 'runtime.{field}' must be a string or null")
    for slot in ("worker", "review", "title", "executor"):
        if require_slots and slot != "executor" and slot not in obj:
            errs.append(f"{label} missing '{slot}'")
            continue
        if slot not in obj:
            continue
        val = obj.get(slot)
        if slot == "executor" and val is None:
            continue
        if not isinstance(val, dict):
            errs.append(f"{label} '{slot}' must be an object")
            continue
        for field in ("provider", "model", "variant"):
            if (
                field in val
                and val[field] is not None
                and not isinstance(val[field], str)
            ):
                errs.append(f"{label} '{slot}.{field}' must be a string or null")
    for list_key in ("fallbacks", "forbidden"):
        if require_slots and list_key not in obj:
            errs.append(f"{label} missing '{list_key}'")
            continue
        if list_key not in obj:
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


def _resolve_profile_chain(profiles: dict, pname: str, label: str):
    chain, seen, cur = [], set(), pname
    while True:
        if cur in seen:
            return None, f"{label} profiles.{pname} has cyclic 'extends' ({cur})"
        seen.add(cur)
        entry = profiles.get(cur)
        if not isinstance(entry, dict):
            return (
                None,
                f"{label} profile '{cur}' referenced by 'extends' not found in 'profiles'",
            )
        chain.append(entry)
        parent = entry.get("extends")
        if not isinstance(parent, str) or not parent.strip():
            break
        cur = parent.strip()
    merged = {}
    for layer in reversed(chain):
        merged = _merge_models_config(merged, layer)
    merged.pop("extends", None)
    return merged, ""


def _validate_models_document(obj, label: str, is_local: bool = False) -> list:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    errs = []
    if "active" in obj:
        if not isinstance(obj["active"], str) or not obj["active"].strip():
            errs.append(f"{label} 'active' must be a non-empty string")
    if "profiles" in obj:
        profiles = obj.get("profiles")
        if not isinstance(profiles, dict) or (not is_local and not profiles):
            errs.append(f"{label} 'profiles' must be a non-empty object")
        else:
            for pname, pval in profiles.items():
                if not isinstance(pname, str) or not pname.strip():
                    errs.append(f"{label} profile name must be a non-empty string")
                    continue
                has_extends = (
                    isinstance(pval, dict)
                    and isinstance(pval.get("extends"), str)
                    and bool(pval["extends"].strip())
                )
                errs.extend(
                    _validate_models_schema(
                        pval,
                        f"{label} profiles.{pname}",
                        require_slots=(not is_local and not has_extends),
                    )
                )
            if not is_local:
                for pname in profiles:
                    resolved, r_err = _resolve_profile_chain(profiles, pname, label)
                    if r_err:
                        errs.append(r_err)
                    elif resolved is not None:
                        errs.extend(
                            _validate_models_schema(
                                resolved,
                                f"{label} profiles.{pname}",
                                require_slots=True,
                            )
                        )
                active = str(obj.get("active") or "").strip()
                if not active:
                    errs.append(f"{label} missing 'active' profile name")
                elif active not in profiles:
                    errs.append(
                        f"{label} active profile '{active}' not found in 'profiles'"
                    )
        if is_local:
            errs.extend(_validate_models_schema(obj, label, require_slots=False))
        return errs
    return errs + _validate_models_schema(obj, label, require_slots=(not is_local))


def _merge_models_config(base: dict, override: dict) -> dict:
    merged = copy.deepcopy(base)
    for text_key in ("description", "mode_policy", "verify", "audit", "extends"):
        if text_key in override and override[text_key] is not None:
            merged[text_key] = str(override[text_key])
    if "runtime" in override:
        if override["runtime"] is None:
            merged.pop("runtime", None)
        elif isinstance(override["runtime"], dict):
            cur_rt = (
                copy.deepcopy(merged.get("runtime"))
                if isinstance(merged.get("runtime"), dict)
                else {}
            )
            cur_rt.update(copy.deepcopy(override["runtime"]))
            merged["runtime"] = cur_rt
    for slot in ("worker", "review", "title", "executor"):
        if slot in override:
            if slot == "executor" and override[slot] is None:
                merged.pop("executor", None)
            elif isinstance(override[slot], dict):
                cur = (
                    copy.deepcopy(merged.get(slot))
                    if isinstance(merged.get(slot), dict)
                    else {}
                )
                cur.update(copy.deepcopy(override[slot]))
                merged[slot] = cur
    for list_key in ("fallbacks", "forbidden"):
        if list_key in override:
            merged[list_key] = copy.deepcopy(override[list_key])
    return merged


def _resolve_models_document(
    base_obj: dict, local_obj: dict = None, profile_override: str = None
):
    local_obj = local_obj if isinstance(local_obj, dict) else {}
    if isinstance(base_obj.get("profiles"), dict):
        profiles = copy.deepcopy(base_obj["profiles"])
        local_profiles = local_obj.get("profiles")
        if isinstance(local_profiles, dict):
            for pname, pval in local_profiles.items():
                if pname in profiles and isinstance(pval, dict):
                    profiles[pname] = _merge_models_config(profiles[pname], pval)
                elif isinstance(pval, dict):
                    profiles[pname] = copy.deepcopy(pval)
        req_profile = (
            str(profile_override).strip()
            if profile_override is not None and str(profile_override).strip()
            else (
                str(local_obj.get("active") or "").strip()
                or str(base_obj.get("active") or "").strip()
            )
        )
        if req_profile not in profiles:
            avail = ", ".join(sorted(profiles.keys()))
            return None, f"Unknown model profile '{req_profile}' (available: {avail})"
        resolved_base, chain_err = _resolve_profile_chain(
            profiles, req_profile, "dotagents/.agents/models.json"
        )
        if chain_err:
            return None, chain_err
        resolved = _merge_models_config(resolved_base, local_obj)
        resolved.pop("extends", None)
        resolved["profile"] = req_profile
        return resolved, ""
    if profile_override is not None and str(profile_override).strip():
        return None, "dotagents/.agents/models.json does not define named 'profiles'"
    resolved = _merge_models_config(base_obj, local_obj)
    resolved.pop("extends", None)
    resolved.setdefault("profile", "default")
    return resolved, ""


def load_dotagents_models(
    dot_root: Path, home: Path = None, profile_override: str = None
):
    base_path = dot_root / ".agents" / "models.json"
    if not base_path.is_file():
        return None, f"Missing models manifest: {to_slash(base_path)}"
    try:
        base_obj = json.loads(read_utf8(base_path))
    except Exception as exc:
        return None, f"Invalid JSON in {to_slash(base_path)}: {exc}"
    errs = _validate_models_document(
        base_obj, "dotagents/.agents/models.json", is_local=False
    )
    if errs:
        return None, "; ".join(errs)

    local_obj = None
    if home is not None:
        local_path = get_dotagents_local_models_path(home)
        if local_path.is_file():
            try:
                local_obj = json.loads(read_utf8(local_path))
            except Exception as exc:
                return None, f"Invalid JSON in {to_slash(local_path)}: {exc}"
            local_errs = _validate_models_document(
                local_obj, to_slash(local_path), is_local=True
            )
            if local_errs:
                return None, "; ".join(local_errs)
    return _resolve_models_document(
        base_obj, local_obj, profile_override=profile_override
    )


def _save_local_model_profile(home: Path, profile_name: str, check_only: bool):
    local_path = get_dotagents_local_models_path(home)
    st = get_json_state(local_path)
    if st["error"]:
        return (
            "Model profile override",
            str(local_path),
            "[ERROR]",
            f"Cannot parse existing JSON: {st['error']}",
        )
    desired = copy.deepcopy(st["obj"]) if isinstance(st["obj"], dict) else {}
    desired["active"] = profile_name
    return sync_json_object(
        "Model profile override",
        local_path,
        desired,
        st,
        check_only,
        ok_detail=f"active profile already '{profile_name}'",
        create_detail=f"Set active profile to '{profile_name}'",
        update_detail=f"Switched active profile to '{profile_name}'",
    )


def _format_model_slot_summary(slot: dict, role: str) -> str:
    slot = slot if isinstance(slot, dict) else {}
    model = "" if slot.get("model") is None else str(slot.get("model")).strip()
    variant = "" if slot.get("variant") is None else str(slot.get("variant")).strip()
    provider = str(slot.get("provider") or "opencode").strip() or "opencode"
    if _is_auto_model(model):
        role_desc = (
            "optimal fast/cost-effective available coding model"
            if role == "worker"
            else "optimal available review model"
        )
        var_part = f"; prefer variant `{variant}` when supported" if variant else ""
        return (
            f"auto (call `orchestrator_capabilities` and pick the {role_desc} "
            f"under `{provider}`{var_part})"
        )
    var_part = f" (`variant`: `{variant}`)" if variant else ""
    return f"`{model}`{var_part}"


def _render_model_placeholders(text: str, models: dict) -> str:
    if not isinstance(models, dict):
        return text
    worker = models.get("worker") if isinstance(models.get("worker"), dict) else {}
    review = models.get("review") if isinstance(models.get("review"), dict) else {}
    title = models.get("title") if isinstance(models.get("title"), dict) else {}
    executor = (
        models.get("executor") if isinstance(models.get("executor"), dict) else None
    )
    fallbacks = [
        str(m).strip()
        for m in (
            models.get("fallbacks") if isinstance(models.get("fallbacks"), list) else []
        )
        if m is not None and str(m).strip()
    ]
    forbidden = [
        str(p).strip()
        for p in (
            models.get("forbidden") if isinstance(models.get("forbidden"), list) else []
        )
        if p is not None and str(p).strip()
    ]
    worker_model = (
        "auto"
        if _is_auto_model(worker.get("model"))
        else str(worker.get("model")).strip()
    )
    review_model = (
        "auto"
        if _is_auto_model(review.get("model"))
        else str(review.get("model")).strip()
    )
    title_model = (
        "auto"
        if _is_auto_model(title.get("model"))
        else str(title.get("model")).strip()
    )
    profile_name = str(models.get("profile") or "default").strip() or "default"
    audit_mode = str(models.get("audit") or "full").strip() or "full"
    audit_map = {
        "full": "Full Orchestrator gate (start plan, core/security edits, and final verification).",
        "start-only": "Start-only Orchestrator audit (verify goal, criteria, verify cmd, and branch/worktree ONCE at launch; return only on `LOOP_STATUS: ESCALATE` / 2 consecutive failures / visual `read_file` / user request).",
        "none": "No routine Orchestrator audit (escalate only on fatal blockers or 2 consecutive failures).",
    }
    audit_summary = audit_map.get(audit_mode, audit_map["full"])
    rt = models.get("runtime") if isinstance(models.get("runtime"), dict) else {}
    rt_url = str(rt.get("health_url") or "").strip()
    rt_cmd = str(rt.get("start_cmd") or "").strip()
    runtime_summary = (
        f"if `{rt_url}` is down, auto-start via `{rt_cmd}`"
        if (rt_url and rt_cmd)
        else (
            f"auto-start via `{rt_cmd}`" if rt_cmd else "none (cloud/managed provider)"
        )
    )
    mode_policy = (
        str(models.get("mode_policy") or "").strip()
        or "Balanced delegation between Orchestrator and worker."
    )
    executor_summary = (
        f"{_format_model_slot_summary(executor, 'worker')} (Tier-2 leaf; 1-hop max, serialized GPU)"
        if executor is not None
        else "none (single-tier direct execution)"
    )
    values = {
        "profile": profile_name,
        "audit": audit_mode,
        "audit.summary": audit_summary,
        "runtime.summary": runtime_summary,
        "executor.summary": executor_summary,
        "mode.policy": mode_policy,
        "worker.provider": str(worker.get("provider") or "opencode").strip()
        or "opencode",
        "worker.model": worker_model,
        "worker.variant": str(worker.get("variant") or "").strip(),
        "worker.summary": _format_model_slot_summary(worker, "worker"),
        "review.provider": str(review.get("provider") or "opencode").strip()
        or "opencode",
        "review.model": review_model,
        "review.variant": str(review.get("variant") or "").strip(),
        "review.summary": _format_model_slot_summary(review, "review"),
        "title.model": title_model,
        "fallbacks.summary": (
            ", ".join(f"`{m}`" for m in fallbacks)
            if fallbacks
            else "auto (pick next available free/local model via `orchestrator_capabilities`)"
        ),
        "forbidden.summary": (
            ", ".join(f"`{p}`" for p in forbidden) if forbidden else "none"
        ),
    }

    def _replace(match):
        key = match.group(1)
        return values[key] if key in values else match.group(0)

    return MODEL_PLACEHOLDER_RE.sub(_replace, text)


def _render_gemini_md_block(always_on_rules: list, models: dict = None) -> str:
    sections = "\n\n".join(
        f"<!-- source: {rel} -->\n{_render_model_placeholders(body, models)}"
        for rel, body in always_on_rules
    )
    return (
        f"{GEMINI_MD_START}\n{sections}\n{GEMINI_MD_END}"
        if sections
        else f"{GEMINI_MD_START}\n{GEMINI_MD_END}"
    )


def _merge_gemini_md(existing_text, block: str):
    if existing_text is None:
        return block + "\n", ""
    norm = existing_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not norm.strip():
        return block + "\n", ""
    start_count = norm.count(GEMINI_MD_START)
    end_count = norm.count(GEMINI_MD_END)
    if start_count > 1 or end_count > 1 or start_count != end_count:
        return "", "Malformed dotagents managed block markers in GEMINI.md"
    if start_count == 1:
        start_idx = norm.index(GEMINI_MD_START)
        end_idx = norm.index(GEMINI_MD_END)
        if end_idx < start_idx:
            return "", "Malformed dotagents managed block markers in GEMINI.md"
        merged = norm[:start_idx] + block + norm[end_idx + len(GEMINI_MD_END) :]
        return (merged if merged.endswith("\n") else merged + "\n"), ""
    return norm.rstrip() + "\n\n" + block + "\n", ""


def _merge_gemini_entries(
    existing_obj, desired_paths: list, dot_slash: str, home: Path = None
) -> dict:
    base = copy.deepcopy(existing_obj) if isinstance(existing_obj, dict) else {}
    existing_entries = (
        base.get("entries") if isinstance(base.get("entries"), list) else []
    )
    key_fn = (lambda p: to_slash(p).lower()) if IS_WINDOWS else to_slash
    managed_prefix = key_fn(dot_slash) + "/.agents/"

    desired_specs = []
    for item in desired_paths:
        if isinstance(item, dict):
            spec = copy.deepcopy(item)
            spec["path"] = to_slash(spec.get("path", ""))
        else:
            spec = {"path": to_slash(item)}
        if spec["path"]:
            desired_specs.append(spec)
    desired_keys = {key_fn(spec["path"]) for spec in desired_specs}

    kept, seen = [], set()
    existing_by_key = {}
    for entry in existing_entries:
        if (
            not isinstance(entry, dict)
            or "path" not in entry
            or entry.get("path") is None
        ):
            kept.append(copy.deepcopy(entry))
            continue
        raw_p = str(entry.get("path", "")).strip()
        if not raw_p:
            continue
        norm_p = to_slash(raw_p)
        np = key_fn(norm_p)
        if np in desired_keys:
            if np not in existing_by_key:
                existing_by_key[np] = copy.deepcopy(entry)
            continue
        if np.startswith(managed_prefix):
            continue
        if GEMINI_RULE_OR_SKILL_RE.search(norm_p):
            if (
                raw_p.startswith(("~/", "~\\")) or os.path.isabs(raw_p)
            ) and not resolve_user_path(raw_p, home).exists():
                continue
        if np not in seen:
            kept.append(copy.deepcopy(entry))
            seen.add(np)

    for spec in desired_specs:
        np = key_fn(spec["path"])
        if np not in seen:
            ent = copy.deepcopy(existing_by_key.get(np, {}))
            for k, v in spec.items():
                ent[k] = copy.deepcopy(v)
            kept.append(ent)
            seen.add(np)

    base["entries"] = kept
    return base


def _merge_opencode_config(
    oc_desired: dict,
    defaults: dict,
    dot_slash: str,
    common_rules: list,
    home: Path,
    managed_rule_dirs: list = None,
    models: dict = None,
) -> dict:
    managed_prefixes = [f"{dot_slash}/.agents/rules/"] + [
        f"{to_slash(d)}/" for d in (managed_rule_dirs or [])
    ]
    key_fn = (lambda s: s.lower()) if IS_WINDOWS else (lambda s: s)
    common_basenames = {key_fn(Path(rp).name) for rp in common_rules}
    instructions, seen = [], set()
    for entry in (
        oc_desired.get("instructions")
        if isinstance(oc_desired.get("instructions"), list)
        else []
    ):
        if entry is None:
            continue
        entry_text = str(entry)
        norm = entry_text.replace("\\", "/")
        norm_low = norm.lower()
        if any(norm_low.startswith(pfx.lower()) for pfx in managed_prefixes):
            continue
        if (not re.match(r"^https?://", norm)) and RULE_PATH_RE.search(norm):
            if "/rules/commander/" in norm_low:
                continue
            is_abs_or_home = entry_text.startswith(("~/", "~\\")) or os.path.isabs(
                entry_text
            )
            if (
                is_abs_or_home
                and "/rules/common/" in norm_low
                and key_fn(Path(norm).name) in common_basenames
            ):
                continue
            if is_abs_or_home and (not any(ch in entry_text for ch in ("*", "?", "["))):
                if not resolve_user_path(entry_text, home).is_file():
                    continue
        ekey = key_fn(norm)
        if ekey not in seen:
            instructions.append(entry_text)
            seen.add(ekey)
    for rp in common_rules:
        rkey = key_fn(rp)
        if rkey not in seen:
            instructions.append(rp)
            seen.add(rkey)
    oc_desired["instructions"] = instructions

    for key in ("model", "formatter", "tool_output"):
        if key in defaults:
            oc_desired[key] = copy.deepcopy(defaults[key])

    agents = (
        oc_desired.get("agents") if isinstance(oc_desired.get("agents"), dict) else {}
    )
    for k, v in (
        defaults.get("agents") if isinstance(defaults.get("agents"), dict) else {}
    ).items():
        agents[k] = copy.deepcopy(v)

    if isinstance(models, dict):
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

    oc_desired["agents"] = agents

    defaults_commands = defaults.get("commands")
    if isinstance(defaults_commands, dict):
        commands = (
            copy.deepcopy(oc_desired.get("commands"))
            if isinstance(oc_desired.get("commands"), dict)
            else {}
        )
        for k, v in defaults_commands.items():
            commands[k] = copy.deepcopy(v)
        oc_desired["commands"] = commands

    default_policies = [
        copy.deepcopy(p)
        for p in (
            defaults.get("policies")
            if isinstance(defaults.get("policies"), list)
            else []
        )
        if isinstance(p, dict)
    ]
    default_sigs = {
        (str(p.get("action", "")), str(p.get("resource", ""))) for p in default_policies
    }
    user_policies, user_idx = [], {}
    for p in (
        oc_desired.get("policies")
        if isinstance(oc_desired.get("policies"), list)
        else []
    ):
        if not isinstance(p, dict):
            continue
        sig = (str(p.get("action", "")), str(p.get("resource", "")))
        if sig in default_sigs:
            continue
        if sig in user_idx:
            user_policies[user_idx[sig]] = None
        user_idx[sig] = len(user_policies)
        user_policies.append(copy.deepcopy(p))
    oc_desired["policies"] = [
        p for p in user_policies if p is not None
    ] + default_policies
    return oc_desired


# --- Module handlers & declarative registry ---


def _sync_gemini_targets(
    rows: list,
    home: Path,
    dot_root: Path,
    dot_slash: str,
    rule_dirs: list,
    check_only: bool,
    models: dict = None,
    models_err: str = "",
):
    gemini_dir = home / ".gemini" / "config"
    gemini_md = home / ".gemini" / "GEMINI.md"
    rules_cfg = gemini_dir / "rules.json"

    def _sync_json(label: str, cfg: Path, desired_paths: list):
        st = get_json_state(cfg)
        desired = (
            {}
            if st["error"]
            else _merge_gemini_entries(st["obj"], desired_paths, dot_slash, home)
        )
        rows.append(sync_json_object(label, cfg, desired, st, check_only))

    _sync_json(
        "Antigravity skills.json",
        gemini_dir / "skills.json",
        [f"{dot_slash}/.agents/skills"],
    )

    always_on_rules, conditional_entries, rule_err = load_dotagents_rules(
        dot_root, rule_dirs
    )
    if rule_err:
        rows.append(("Antigravity GEMINI.md", str(gemini_md), "[ERROR]", rule_err))
        rows.append(("Antigravity rules.json", str(rules_cfg), "[ERROR]", rule_err))
        return

    existing_md, read_md_err = None, ""
    if gemini_md.is_file():
        try:
            existing_md = gemini_md.read_bytes().decode("utf-8-sig")
        except Exception as exc:
            read_md_err = f"Cannot read {gemini_md}: {exc}"
    if models_err:
        rows.append(("Antigravity GEMINI.md", str(gemini_md), "[ERROR]", models_err))
    elif read_md_err:
        rows.append(("Antigravity GEMINI.md", str(gemini_md), "[ERROR]", read_md_err))
    else:
        merged_md, merge_err = _merge_gemini_md(
            existing_md, _render_gemini_md_block(always_on_rules, models)
        )
        if merge_err:
            rows.append(("Antigravity GEMINI.md", str(gemini_md), "[ERROR]", merge_err))
        else:
            rows.append(
                sync_text_file(
                    "Antigravity GEMINI.md",
                    gemini_md,
                    merged_md,
                    check_only,
                    ok_detail="Managed rules block matches",
                    create_detail="Created with dotagents always_on rules",
                    update_detail="Updated dotagents always_on rules",
                )
            )
    if conditional_entries or rules_cfg.is_file():
        _sync_json("Antigravity rules.json", rules_cfg, conditional_entries)
    else:
        rows.append(
            (
                "Antigravity rules.json",
                str(rules_cfg),
                "[OK]",
                "Not needed (all rules in GEMINI.md)",
            )
        )


def _sync_hook_config(rows: list, home: Path, dot_slash: str, check_only: bool):
    hooks_json = home / ".gemini" / "config" / "hooks.json"
    hooks_state = get_json_state(hooks_json)
    if hooks_state["error"]:
        rows.append(
            sync_json_object(
                "Antigravity hooks.json", hooks_json, {}, hooks_state, check_only
            )
        )
        return
    hooks_desired = (
        copy.deepcopy(hooks_state["obj"]) if hooks_state["obj"] is not None else {}
    )
    hooks_desired.pop("agentcontrol-session-start", None)
    hook_script = f"{dot_slash}/.agents/hooks/session-start.mjs"
    hook_cmd = (
        f"node {shlex.quote(hook_script)}"
        if (not IS_WINDOWS and any(ch in hook_script for ch in ("$", "`", '"', "\\")))
        else f'node "{hook_script}"'
    )
    hooks_desired["dotagents-session-start"] = {
        "SessionStart": [{"type": "command", "command": hook_cmd, "timeout": 10}]
    }
    rows.append(
        sync_json_object(
            "Antigravity hooks.json",
            hooks_json,
            hooks_desired,
            hooks_state,
            check_only,
            ok_detail="SessionStart hook already current",
            create_detail="Created with SessionStart hook",
            update_detail="Upserted SessionStart hook",
        )
    )


def _sync_opencode_target(
    rows: list,
    home: Path,
    dot_root: Path,
    dot_slash: str,
    rule_dirs: list,
    check_only: bool,
    models: dict = None,
    models_err: str = "",
):
    common_rules, skipped_oc_rules, oc_rule_err = load_opencode_common_rules(
        dot_root, rule_dirs
    )
    managed_rule_dirs = [d for d in (rule_dirs or []) if not _is_commander_rule_dir(d)]

    oc_path = get_opencode_config_path(home)
    if oc_rule_err:
        rows.append(("OpenCode instructions", str(oc_path), "[ERROR]", oc_rule_err))
        return
    if models_err:
        rows.append(("OpenCode instructions", str(oc_path), "[ERROR]", models_err))
        return
    if skipped_oc_rules:
        print(
            f"[WARN] Skipping non-always_on rule(s) for OpenCode instructions: {', '.join(skipped_oc_rules)}",
            file=sys.stderr,
        )
    if oc_path.with_suffix(".json").is_file() and not oc_path.is_file():
        print(
            f"[WARN] Existing opencode.json found at {oc_path.with_suffix('.json')}; setup writes opencode.jsonc separately.",
            file=sys.stderr,
        )
    defaults_path = dot_root / ".agents" / "opencode.defaults.json"
    try:
        defaults = (
            json.loads(read_utf8(defaults_path)) if defaults_path.is_file() else None
        )
        defaults_err = (
            "File missing"
            if not defaults_path.is_file()
            else (
                ""
                if isinstance(defaults, dict)
                else "Empty or non-object JSON document"
            )
        )
    except Exception as exc:
        defaults, defaults_err = None, f"Invalid JSON: {exc}"

    if defaults_err:
        rows.append(("OpenCode defaults", str(defaults_path), "[ERROR]", defaults_err))
        return
    oc_state = get_json_state(oc_path)
    if oc_state["error"]:
        rows.append(
            (
                "OpenCode instructions",
                str(oc_path),
                "[ERROR]",
                f"Cannot parse existing JSONC: {oc_state['error']}",
            )
        )
        return
    base = (
        copy.deepcopy(oc_state["obj"])
        if oc_state["obj"] is not None
        else {"$schema": "https://opencode.ai/config.json"}
    )
    try:
        oc_desired = _merge_opencode_config(
            base,
            defaults,
            dot_slash,
            common_rules,
            home,
            managed_rule_dirs=managed_rule_dirs,
            models=models,
        )
        rows.append(
            sync_json_object(
                "OpenCode instructions",
                oc_path,
                oc_desired,
                oc_state,
                check_only,
                ok_detail="defaults/instructions already current",
                create_detail="Created with defaults and always_on common instructions",
                update_detail="Updated defaults and always_on common instructions",
            )
        )
    except Exception as exc:
        rows.append(
            (
                "OpenCode instructions",
                str(oc_path),
                "[ERROR]",
                f"Failed to build JSON: {exc}",
            )
        )


def sync_dotagents(
    home: Path, check_only: bool, skip_claude: bool, profile_override: str = None
):
    dot_root = REPO_ROOT / "dotagents"
    dot_slash = to_slash(dot_root)
    rows = []

    if shutil.which("node") is None:
        print(
            "[WARN] 'node' command not found in PATH; Antigravity SessionStart hook requires Node.js at runtime.",
            file=sys.stderr,
        )

    skills_target = dot_root / ".agents" / "skills"
    rule_dirs, rule_dirs_err = load_dotagents_rule_dirs(dot_root)
    rules_arg = rule_dirs if not rule_dirs_err else None
    models, models_err = load_dotagents_models(
        dot_root, home, profile_override=profile_override
    )
    if profile_override and not models_err:
        rows.append(_save_local_model_profile(home, models["profile"], check_only))

    _sync_gemini_targets(
        rows,
        home,
        dot_root,
        dot_slash,
        rules_arg,
        check_only,
        models=models,
        models_err=models_err,
    )
    _sync_hook_config(rows, home, dot_slash, check_only)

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

    _sync_opencode_target(
        rows,
        home,
        dot_root,
        dot_slash,
        rules_arg,
        check_only,
        models=models,
        models_err=models_err,
    )

    return all(r[2] != "[ERROR]" for r in rows), rows


def _validate_global_json_file(
    assert_true, label: str, path: Path, require_exists: bool = True
):
    exists = path.is_file()
    if require_exists:
        assert_true(exists, f"{label} exists")
    if not exists:
        return None
    assert_true(not has_bom(path), f"{label} has no BOM")
    st = get_json_state(path)
    assert_true(
        (not st["error"]) and (st["obj"] is not None), f"{label} parses cleanly"
    )
    return st["obj"]


def _validate_global_gemini(
    home: Path,
    assert_true,
    dot_slash: str,
    always_on_rules: list,
    conditional_entries: list,
    rule_err: str,
    models: dict = None,
    models_err: str = "",
):
    exp_skills = f"{dot_slash}/.agents/skills"
    gemini_md = home / ".gemini" / "GEMINI.md"
    assert_true(gemini_md.is_file(), "Global GEMINI.md exists")
    if gemini_md.is_file():
        try:
            raw_md = gemini_md.read_bytes()
        except OSError as exc:
            assert_true(False, f"Global GEMINI.md is readable: {exc}")
        else:
            assert_true(
                not raw_md.startswith(b"\xef\xbb\xbf"), "Global GEMINI.md has no BOM"
            )
            assert_true(b"\r" not in raw_md, "Global GEMINI.md uses LF line endings")
            if (not rule_err) and (not models_err):
                expected_block = _render_gemini_md_block(always_on_rules, models)
                assert_true(
                    expected_block in raw_md.decode("utf-8-sig", errors="replace"),
                    "Global GEMINI.md contains current dotagents always_on block",
                )

    cmp_fn = (lambda s: s.lower()) if IS_WINDOWS else (lambda s: s)
    skills_obj = _validate_global_json_file(
        assert_true, "Global skills.json", home / ".gemini" / "config" / "skills.json"
    )
    if skills_obj is not None:
        raw_entries = skills_obj.get("entries")
        assert_true(
            isinstance(raw_entries, list), "Global skills.json 'entries' is a list"
        )
        paths = [
            to_slash(e.get("path", ""))
            for e in (raw_entries if isinstance(raw_entries, list) else [])
            if isinstance(e, dict)
        ]
        assert_true(
            cmp_fn(exp_skills) in {cmp_fn(p) for p in paths},
            f"Global skills.json references {exp_skills}",
        )

    rules_obj = _validate_global_json_file(
        assert_true,
        "Global rules.json",
        home / ".gemini" / "config" / "rules.json",
        require_exists=bool(conditional_entries),
    )
    if rules_obj is not None:
        raw_entries = rules_obj.get("entries")
        assert_true(
            isinstance(raw_entries, list), "Global rules.json 'entries' is a list"
        )
        entries_list = raw_entries if isinstance(raw_entries, list) else []
        if conditional_entries:
            by_path = {
                cmp_fn(to_slash(e.get("path", ""))): e
                for e in entries_list
                if isinstance(e, dict)
            }
            for cond in conditional_entries:
                ent = by_path.get(cmp_fn(cond["path"]))
                assert_true(
                    ent is not None and ent.get("include_only") == cond["include_only"],
                    f"Global rules.json references {cond['path']} with include_only",
                )
        else:
            managed_rules_base = cmp_fn(f"{dot_slash}/.agents/rules")
            paths = [
                cmp_fn(to_slash(e.get("path", "")))
                for e in entries_list
                if isinstance(e, dict)
            ]
            assert_true(
                not any(
                    p == managed_rules_base or p.startswith(managed_rules_base + "/")
                    for p in paths
                ),
                "Global rules.json has no stale managed dotagents/rules entries",
            )


def _validate_global_hooks(home: Path, assert_true, dot_slash: str):
    hooks_obj = _validate_global_json_file(
        assert_true, "Global hooks.json", home / ".gemini" / "config" / "hooks.json"
    )
    if hooks_obj is None:
        return
    assert_true(
        "agentcontrol-session-start" not in hooks_obj,
        "Global hooks.json has no legacy agentcontrol-session-start entry",
    )
    hook_entry = hooks_obj.get("dotagents-session-start")
    assert_true(
        isinstance(hook_entry, dict),
        "Global hooks.json dotagents-session-start is an object",
    )
    sess = hook_entry.get("SessionStart") if isinstance(hook_entry, dict) else None
    assert_true(isinstance(sess, list), "Global hooks.json SessionStart is a list")
    expected_hook = f"{dot_slash}/.agents/hooks/session-start.mjs"
    cmds = [
        str(h.get("command", ""))
        for h in (sess if isinstance(sess, list) else [])
        if isinstance(h, dict)
    ]

    def _cmd_refs_hook(raw_cmd: str) -> bool:
        if expected_hook in to_slash(raw_cmd):
            return True
        try:
            tokens = shlex.split(raw_cmd, posix=(not IS_WINDOWS))
        except ValueError:
            return False
        return any(to_slash(tok) == expected_hook for tok in tokens)

    assert_true(len(cmds) > 0, "Global hooks.json SessionStart has an entry")
    assert_true(
        any(_cmd_refs_hook(c) for c in cmds),
        "Global hooks.json SessionStart references the hook script",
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


def _validate_global_opencode(
    home: Path,
    assert_true,
    dot_root: Path,
    dot_slash: str,
    rule_dirs: list,
    models: dict = None,
    models_err: str = "",
):
    cmp_fn = (lambda s: s.lower()) if IS_WINDOWS else (lambda s: s)
    oc_path = get_opencode_config_path(home)
    oc = _validate_global_json_file(assert_true, "Global opencode.jsonc", oc_path)
    if oc is None:
        return
    bak_candidates = sorted(
        [p for p in oc_path.parent.glob(f"{oc_path.name}.bak*") if p.is_file()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if ("provider" not in oc and "providers" not in oc) and bak_candidates:
        bst = get_json_state(bak_candidates[0])
        if bst["obj"] and ("provider" in bst["obj"] or "providers" in bst["obj"]):
            try:
                within_5s = (
                    abs(oc_path.stat().st_mtime - bak_candidates[0].stat().st_mtime)
                    <= 5
                )
            except OSError:
                within_5s = False
            if within_5s:
                assert_true(
                    False, "Global opencode.jsonc lost the 'provider'/'providers' key"
                )
            else:
                print(
                    f"[WARN] Global opencode.jsonc no longer has 'provider'/'providers' compared to older backup {bak_candidates[0].name}",
                    file=sys.stderr,
                )

    common_rules, _skipped, oc_rule_err = load_opencode_common_rules(
        dot_root, rule_dirs
    )
    instr = oc.get("instructions")
    norm_instr = [to_slash(x) for x in instr] if isinstance(instr, list) else []
    norm_set = {cmp_fn(x) for x in norm_instr}
    if oc_rule_err:
        assert_true(False, f"OpenCode common rules resolve cleanly ({oc_rule_err})")
        has_all_common = False
    else:
        has_all_common = all(cmp_fn(cr) in norm_set for cr in common_rules)
    assert_true(
        isinstance(instr, list)
        and (
            not any(
                (not re.match(r"^https?://", x)) and ("rules/commander" in x.lower())
                for x in norm_instr
            )
        )
        and has_all_common,
        "Global opencode.jsonc instructions contain managed always_on rules without commander rules",
    )
    managed_prefixes = [f"{dot_slash.lower()}/.agents/"]
    if not oc_rule_err:
        managed_prefixes.extend(f"{to_slash(d).lower()}/" for d in (rule_dirs or []))
    if isinstance(instr, list):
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
            s_slash = to_slash(s_i)
            managed = bool(RULE_PATH_RE.search(s_slash)) or any(
                s_slash.lower().startswith(pfx) for pfx in managed_prefixes
            )
            if managed:
                assert_true(
                    resolve_user_path(s_i, home).is_file(),
                    f"Global opencode.jsonc instruction '{s_i}' exists",
                )
            elif not resolve_user_path(s_i, home).is_file():
                print(
                    f"[WARN] Non-managed OpenCode instruction path does not exist: {s_i}",
                    file=sys.stderr,
                )

    try:
        defaults = json.loads(
            read_utf8(dot_root / ".agents" / "opencode.defaults.json")
        )
    except Exception as exc:
        assert_true(
            False, f"Could not load opencode.defaults.json for global comparison: {exc}"
        )
        return
    if not isinstance(defaults, dict):
        assert_true(False, "opencode.defaults.json top-level value must be an object")
        return

    if isinstance(models, dict) and not models_err:
        worker_model = (models.get("worker") or {}).get("model")
        if _is_auto_model(worker_model):
            assert_true(
                "model" not in oc,
                "Global opencode.jsonc omits 'model' when worker.model is auto",
            )
        else:
            assert_true(
                _json_equal(oc.get("model"), str(worker_model).strip()),
                "Global opencode.jsonc 'model' matches models.json",
            )
    elif "model" in defaults:
        assert_true(
            _json_equal(oc.get("model"), defaults.get("model")),
            "Global opencode.jsonc 'model' matches defaults",
        )
    assert_true(
        _json_equal(oc.get("formatter"), defaults.get("formatter")),
        "Global opencode.jsonc 'formatter' matches defaults",
    )
    assert_true(
        _json_equal(oc.get("tool_output"), defaults.get("tool_output")),
        "Global opencode.jsonc 'tool_output' matches defaults",
    )
    oc_agents = oc.get("agents")
    assert_true(
        isinstance(oc_agents, dict), "Global opencode.jsonc 'agents' is an object"
    )
    defaults_agents = defaults.get("agents")
    if isinstance(defaults_agents, dict):
        for k, v in defaults_agents.items():
            if k == "title" and isinstance(models, dict) and not models_err:
                continue
            assert_true(
                isinstance(oc_agents, dict) and _json_equal(oc_agents.get(k), v),
                f"Global opencode.jsonc 'agents.{k}' matches defaults",
            )
    if isinstance(models, dict) and not models_err:
        title_model = (models.get("title") or {}).get("model")
        actual_title = (
            ((oc_agents or {}).get("title") or {}).get("model")
            if isinstance(oc_agents, dict) and isinstance(oc_agents.get("title"), dict)
            else None
        )
        if _is_auto_model(title_model):
            assert_true(
                actual_title is None,
                "Global opencode.jsonc omits 'agents.title.model' when title.model is auto",
            )
        else:
            assert_true(
                _json_equal(actual_title, str(title_model).strip()),
                "Global opencode.jsonc 'agents.title.model' matches models.json",
            )
    defaults_commands = defaults.get("commands")
    if isinstance(defaults_commands, dict):
        oc_commands = oc.get("commands")
        assert_true(
            isinstance(oc_commands, dict),
            "Global opencode.jsonc 'commands' is an object",
        )
        for k, v in defaults_commands.items():
            assert_true(
                isinstance(oc_commands, dict) and _json_equal(oc_commands.get(k), v),
                f"Global opencode.jsonc 'commands.{k}' matches defaults",
            )
    oc_policies = oc.get("policies")

    def _policy_sig(p):
        if not isinstance(p, dict):
            return None
        vals = (p.get("action"), p.get("resource"), p.get("effect"))
        return vals if all(v is None or isinstance(v, str) for v in vals) else None

    oc_sigs = (
        {s for s in (_policy_sig(p) for p in oc_policies) if s is not None}
        if isinstance(oc_policies, list)
        else set()
    )
    defaults_policies = defaults.get("policies")
    if isinstance(defaults_policies, list):
        for p in defaults_policies:
            sig = _policy_sig(p)
            if sig is None:
                continue
            action, resource, effect = sig
            assert_true(
                isinstance(oc_policies, list) and sig in oc_sigs,
                f"Global opencode.jsonc policies include {p.get('action')}:{p.get('resource')}:{p.get('effect')}",
            )
            if (
                isinstance(action, str)
                and isinstance(resource, str)
                and all(ch not in action and ch not in resource for ch in ("*", "?"))
            ):
                assert_true(
                    _policy_effective_effect(oc_policies, action, resource) == effect,
                    f"Global opencode.jsonc effective policy for {action}:{resource} is {effect}",
                )


def validate_global_dotagents(home: Path, assert_true, saved_opts: dict = None):
    saved_opts = saved_opts or {}
    dot_root = REPO_ROOT / "dotagents"
    dot_slash = to_slash(dot_root)
    rule_dirs, rule_dirs_err = load_dotagents_rule_dirs(dot_root)
    rules_arg = rule_dirs if not rule_dirs_err else None
    always_on_rules, conditional_entries, rule_err = load_dotagents_rules(
        dot_root, rules_arg
    )
    assert_true(
        not rule_err,
        f"Local rules resolve cleanly ({rule_err})"
        if rule_err
        else "Local rules resolve cleanly",
    )
    models, models_err = load_dotagents_models(dot_root, home)
    assert_true(
        not models_err,
        f"Model configuration resolves cleanly ({models_err})"
        if models_err
        else "Model configuration resolves cleanly",
    )

    _validate_global_gemini(
        home,
        assert_true,
        dot_slash,
        always_on_rules,
        conditional_entries,
        rule_err,
        models=models,
        models_err=models_err,
    )
    _validate_global_hooks(home, assert_true, dot_slash)
    _validate_global_links(home, assert_true, saved_opts)
    _validate_global_opencode(
        home,
        assert_true,
        dot_root,
        dot_slash,
        rules_arg,
        models=models,
        models_err=models_err,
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
        "desc": "Agent rules, skills, hooks, and OpenCode defaults",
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


def _policy_effective_effect(policies, action: str, resource: str):
    effect = None
    for policy in policies if isinstance(policies, list) else []:
        if not isinstance(policy, dict):
            continue
        p_act = policy.get("action")
        p_res = policy.get("resource")
        p_eff = policy.get("effect")
        if not all(isinstance(v, str) for v in (p_act, p_res, p_eff)):
            continue
        if fnmatch.fnmatchcase(action, p_act) and fnmatch.fnmatchcase(resource, p_res):
            effect = p_eff
    return effect


def _try_read_utf8(path: Path, label: str, assert_true):
    try:
        return read_utf8(path)
    except (OSError, UnicodeDecodeError) as exc:
        assert_true(False, f"{label}: cannot read as UTF-8: {exc}")
        return None


def _strip_md_code(text: str) -> str:
    return re.sub(
        r"`[^`\r\n]+`",
        "",
        re.sub(r"(?:```.*?```|~~~.*?~~~)", "", text, flags=re.DOTALL),
    )


def _validate_md_links(doc_path: Path, text: str, label: str, assert_true):
    for lm in MD_LINK_RE.finditer(_strip_md_code(text)):
        lt = lm.group(1).strip()
        if lt.startswith("<") and ">" in lt:
            lt = lt[1 : lt.index(">")]
        lt = re.sub(r"#.*$", "", lt.split()[0] if lt.split() else "")
        if lt and not re.match(r"^(https?://|#|mailto:)", lt) and not os.path.isabs(lt):
            assert_true(
                (doc_path.parent / unquote(lt)).exists(),
                f"{label}: link '{lt}' resolves",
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
        assert_true(sfile.stat().st_size <= 2500, f"{pfx}: SKILL.md <= 2,500 bytes")
        assert_true(len(stext.splitlines()) <= 40, f"{pfx}: SKILL.md <= 40 lines")
        _validate_md_links(sfile, stext, pfx, assert_true)
    return [d.name for d in skill_dirs]


def _validate_rules(dot_root: Path, assert_true):
    print("\n== Rules ==")
    common_dir = dot_root / ".agents" / "rules" / "common"
    rule_dirs = [common_dir, dot_root / ".agents" / "rules" / "commander"]
    extra_dirs, _ = load_dotagents_rule_dirs(dot_root)
    seen_dirs = {normalize_path(d) for d in rule_dirs}
    for d_str in extra_dirs:
        d_path = Path(d_str)
        d_norm = normalize_path(d_path)
        if d_norm not in seen_dirs:
            rule_dirs.append(d_path)
            seen_dirs.add(d_norm)
    for rdir in rule_dirs:
        rel_dir = (
            to_slash(rdir.relative_to(REPO_ROOT))
            if is_subpath(rdir, REPO_ROOT)
            else to_slash(rdir)
        )
        if not rdir.is_dir():
            assert_true(False, f"Rule directory is missing: {rel_dir}")
            continue
        rfiles = _sorted_md_files(rdir)
        assert_true(len(rfiles) > 0, f"Found {len(rfiles)} rule files in {rel_dir}")
        for rfile in rfiles:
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
            if not _is_commander_rule_dir(to_slash(rdir)):
                assert_true(
                    not COMMON_FORBIDDEN_RE.search(rtext),
                    f"{pfx}: no delegation terms in non-commander rules",
                )
            assert_true(len(rtext.splitlines()) <= 25, f"{pfx}: <= 25 lines")
            assert_true(rfile.stat().st_size <= 1800, f"{pfx}: <= 1,800 bytes")
    rules_root = dot_root / ".agents" / "rules"
    if rules_root.is_dir():
        registered = {normalize_path(Path(d)) for d in extra_dirs}
        for rfile in sorted(rules_root.rglob("*.md"), key=to_slash):
            rel = (
                to_slash(rfile.relative_to(REPO_ROOT))
                if is_subpath(rfile, REPO_ROOT)
                else to_slash(rfile)
            )
            assert_true(
                normalize_path(rfile.parent) in registered,
                f"Rule '{rel}' belongs to a directory registered in rules.json",
            )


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
            for sub in ("common", "commander"):
                rdir = dot_root / ".agents" / "rules" / sub
                for rfile in _sorted_md_files(rdir):
                    assert_true(
                        f"rules/{sub}/{rfile.name}" in rtext,
                        f"dotagents/README.md documents rules/{sub}/{rfile.name}",
                    )


def _validate_manifests(dot_root: Path, assert_true, skill_names: list = None):
    print("\n== Local manifests & hooks ==")
    if skill_names is None:
        skills_dir = dot_root / ".agents" / "skills"
        skill_names = (
            [d.name for d in skills_dir.iterdir() if d.is_dir()]
            if skills_dir.is_dir()
            else []
        )
    valid_skills = set(skill_names)
    rules_json = dot_root / ".agents" / "rules.json"
    assert_true(
        rules_json.is_file(), "Local manifest exists: dotagents/.agents/rules.json"
    )
    if rules_json.is_file():
        try:
            entries = json.loads(read_utf8(rules_json)).get("entries") or []
            assert_true(len(entries) > 0, "dotagents/.agents/rules.json has entries")
            for ent in entries:
                ep = str((ent or {}).get("path", "")).strip()
                if not ep:
                    assert_true(False, "dotagents/.agents/rules.json entry has a path")
                    continue
                abs_ent = Path(ep) if os.path.isabs(ep) else (dot_root / ep)
                assert_true(
                    is_subpath(abs_ent, dot_root),
                    f"dotagents/.agents/rules.json entry '{ep}' is inside dotagents",
                )
                assert_true(
                    abs_ent.exists(),
                    f"dotagents/.agents/rules.json entry '{ep}' exists",
                )
        except Exception as exc:
            assert_true(False, f"dotagents/.agents/rules.json is valid JSON: {exc}")

    models_path = dot_root / ".agents" / "models.json"
    assert_true(
        models_path.is_file(),
        "Local models manifest exists: dotagents/.agents/models.json",
    )
    if models_path.is_file():
        models_obj, models_err = load_dotagents_models(dot_root)
        assert_true(
            not models_err,
            f"dotagents/.agents/models.json is valid ({models_err})"
            if models_err
            else "dotagents/.agents/models.json is valid",
        )
        if models_obj is not None:
            always_on_rules, _cond, r_err = load_dotagents_rules(dot_root)
            if not r_err:
                raw_models = json.loads(read_utf8(models_path))
                profile_names = (
                    sorted(raw_models["profiles"].keys())
                    if isinstance(raw_models.get("profiles"), dict)
                    else [None]
                )
                unresolved = set()
                for pname in profile_names:
                    p_obj, p_err = (
                        load_dotagents_models(dot_root, profile_override=pname)
                        if pname is not None
                        else (models_obj, "")
                    )
                    if not p_err and p_obj is not None:
                        rendered_block = _render_gemini_md_block(always_on_rules, p_obj)
                        unresolved.update(MODEL_PLACEHOLDER_RE.findall(rendered_block))
                unresolved_sorted = sorted(unresolved)
                assert_true(
                    not unresolved_sorted,
                    f"Rendered dotagents rules have no unresolved model placeholders ({', '.join(unresolved_sorted)})"
                    if unresolved_sorted
                    else "Rendered dotagents rules have no unresolved model placeholders",
                )

    defaults_path = dot_root / ".agents" / "opencode.defaults.json"
    assert_true(
        defaults_path.is_file(),
        "Local defaults exist: dotagents/.agents/opencode.defaults.json",
    )
    if defaults_path.is_file():
        try:
            ddata = json.loads(read_utf8(defaults_path))
            for k in ("formatter", "tool_output", "policies"):
                assert_true(
                    k in ddata, f"dotagents/.agents/opencode.defaults.json has '{k}'"
                )
            if "commands" in ddata:
                cmds = ddata.get("commands")
                assert_true(
                    isinstance(cmds, dict),
                    "dotagents/.agents/opencode.defaults.json 'commands' is an object",
                )
                if isinstance(cmds, dict):
                    for cname, cval in cmds.items():
                        assert_true(
                            isinstance(cname, str) and bool(cname.strip()),
                            f"dotagents/.agents/opencode.defaults.json command name is non-empty: {cname}",
                        )
                        assert_true(
                            isinstance(cval, dict)
                            and isinstance(cval.get("template"), str)
                            and bool(cval.get("template").strip()),
                            f"dotagents/.agents/opencode.defaults.json command '{cname}' has non-empty 'template'",
                        )
            policies = ddata.get("policies")
            assert_true(
                isinstance(policies, list),
                "dotagents/.agents/opencode.defaults.json 'policies' is a list",
            )
            if isinstance(policies, list):
                for policy in policies:
                    if not isinstance(policy, dict):
                        assert_true(
                            False,
                            "dotagents/.agents/opencode.defaults.json policy item is an object",
                        )
                        continue
                    action = policy.get("action")
                    resource = policy.get("resource")
                    effect = policy.get("effect")
                    assert_true(
                        isinstance(action, str) and bool(action.strip()),
                        f"dotagents/.agents/opencode.defaults.json policy action is a non-empty string: {action}",
                    )
                    assert_true(
                        isinstance(resource, str) and bool(resource.strip()),
                        f"dotagents/.agents/opencode.defaults.json policy resource is a non-empty string: {resource}",
                    )
                    assert_true(
                        effect in {"allow", "deny"},
                        f"dotagents/.agents/opencode.defaults.json policy effect is allow/deny: {effect}",
                    )
                    if (
                        action == "skill.use"
                        and isinstance(resource, str)
                        and resource.strip()
                        and not any(ch in resource for ch in ("*", "?"))
                    ):
                        assert_true(
                            resource in valid_skills,
                            f"dotagents/.agents/opencode.defaults.json policy resource '{resource}' is an existing skill",
                        )
        except Exception as exc:
            assert_true(
                False, f"dotagents/.agents/opencode.defaults.json is valid JSON: {exc}"
            )

    hook_mjs = dot_root / ".agents" / "hooks" / "session-start.mjs"
    assert_true(
        hook_mjs.is_file(),
        "SessionStart hook exists: dotagents/.agents/hooks/session-start.mjs",
    )
    if hook_mjs.is_file():
        node_exe = shutil.which("node")
        if node_exe:
            assert_true(
                subprocess.run(
                    [node_exe, "--check", str(hook_mjs)], capture_output=True
                ).returncode
                == 0,
                "session-start.mjs passes 'node --check'",
            )
        else:
            print("[SKIP] node --check skipped (node not in PATH)")

    ml_cfg = REPO_ROOT / "nvim" / ".markdownlint.json"
    assert_true(
        ml_cfg.is_file(), "Neovim markdownlint config exists: nvim/.markdownlint.json"
    )
    if ml_cfg.is_file():
        ml_st = get_json_state(ml_cfg)
        assert_true(
            (not ml_st["error"])
            and (not ml_st["has_bom"])
            and (ml_st["obj"] is not None),
            "nvim/.markdownlint.json is valid UTF-8 JSON without BOM",
        )


def _has_python310_paren_with(source_text: str) -> bool:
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


def _check_python_ast_hygiene(pyf: Path, tree, assert_true, source_text: str = ""):
    rel = (
        to_slash(pyf.relative_to(REPO_ROOT))
        if is_subpath(pyf, REPO_ROOT)
        else to_slash(pyf)
    )
    imported, loaded = [], set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            loaded.add(node.id)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound != "_":
                    imported.append(bound)
        elif isinstance(node, ast.ImportFrom) and node.module != "__future__":
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                if bound != "_":
                    imported.append(bound)
    unused_imports = [name for name in imported if name not in loaded]
    if unused_imports:
        for name in unused_imports:
            assert_true(False, f"{rel}: import '{name}' is used")
    elif imported:
        assert_true(True, f"{rel}: all {len(imported)} imports are used")

    seen_defs, dup_defs = set(), []
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if stmt.name in seen_defs:
                dup_defs.append(stmt.name)
            seen_defs.add(stmt.name)
    if dup_defs:
        for name in dup_defs:
            assert_true(False, f"{rel}: no duplicate top-level definition '{name}'")
    elif seen_defs:
        assert_true(
            True, f"{rel}: no duplicate top-level definitions ({len(seen_defs)})"
        )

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
    private_fns = [
        fn
        for fn in tree.body
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        and fn.name.startswith("_")
        and not fn.name.startswith("__")
    ]
    dead_helpers = [
        fn.name
        for fn in private_fns
        if not any(
            isinstance(node, ast.Name)
            and node.id == fn.name
            and isinstance(node.ctx, ast.Load)
            for stmt in tree.body
            if stmt is not fn
            for node in ast.walk(stmt)
        )
    ]
    if dead_helpers:
        for name in dead_helpers:
            assert_true(False, f"{rel}: private helper '{name}' is used")
    elif private_fns:
        assert_true(True, f"{rel}: all {len(private_fns)} private helpers are used")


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
        assert_true(path.stat().st_size <= max_bytes, f"{label} <= {max_bytes:,} bytes")
    _validate_md_links(path, text, label, assert_true)
    return text


def _validate_repo_docs_and_structure(assert_true):
    print("\n== Docs & structure ==")
    readme_text = _validate_doc_file(
        REPO_ROOT / "README.md", "README.md", 80, assert_true
    )
    if readme_text is not None:
        known_flags = set(BOOL_FLAGS) | {"--modules", "--profile"}
        for flag in dict.fromkeys(
            fm.group(1) for fm in re.finditer(r"\./setup\s+(--[a-z0-9-]+)", readme_text)
        ):
            assert_true(
                flag in known_flags,
                f"README.md documents known flag '{flag}'",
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


def _validate_python_files(repo_files: list, setup_py: Path, assert_true):
    py_files = [p for p in repo_files if p.suffix == ".py"]
    if setup_py.is_file() and setup_py not in py_files:
        py_files.insert(0, setup_py)
    for pyf in py_files:
        rel_py, raw_py = to_slash(pyf.relative_to(REPO_ROOT)), pyf.read_bytes()
        assert_true(
            not raw_py.startswith(b"\xef\xbb\xbf"), f"{rel_py}: UTF-8 without BOM"
        )
        assert_true(b"\r" not in raw_py, f"{rel_py}: LF line endings (no CR)")
        try:
            source_py = raw_py.decode("utf-8")
            tree = ast.parse(source_py, filename=str(pyf), feature_version=(3, 8))
            assert_true(True, f"{rel_py}: compiles without syntax errors")
            _check_python_ast_hygiene(pyf, tree, assert_true, source_text=source_py)
        except (SyntaxError, UnicodeDecodeError, ValueError) as exc:
            assert_true(False, f"{rel_py}: syntax/encoding error: {exc}")


def _validate_shell_and_ps1(repo_files: list, assert_true):
    setup_cmd = REPO_ROOT / "setup.cmd"
    assert_true(setup_cmd.is_file(), "setup.cmd exists")
    if setup_cmd.is_file():
        raw_cmd = setup_cmd.read_bytes()
        assert_true(
            not raw_cmd.startswith(b"\xef\xbb\xbf"), "setup.cmd: UTF-8 without BOM"
        )
        assert_true(_is_crlf(raw_cmd), "setup.cmd: CRLF line endings")

    sh_exe, bash_exe = find_posix_sh(), find_posix_bash()
    shell_files = _shell_files(repo_files)
    assert_true(len(shell_files) > 0, f"Found {len(shell_files)} shell/hook files")
    for sf in shell_files:
        rel, raw = to_slash(sf.relative_to(REPO_ROOT)), sf.read_bytes()
        assert_true(not raw.startswith(b"\xef\xbb\xbf"), f"{rel}: UTF-8 without BOM")
        assert_true(b"\r" not in raw, f"{rel}: LF line endings (no CR)")
        first_line = (
            raw.splitlines()[0].decode("utf-8", errors="replace") if raw else ""
        )
        checker = (bash_exe or sh_exe) if "bash" in first_line else sh_exe
        if checker:
            assert_true(
                subprocess.run([checker, "-n", str(sf)], capture_output=True).returncode
                == 0,
                f"{rel}: passes {Path(checker).name} -n",
            )

    ps_exe = shutil.which("powershell.exe") if IS_WINDOWS else None
    for pf in [p for p in repo_files if p.suffix == ".ps1"]:
        rel, raw_ps = to_slash(pf.relative_to(REPO_ROOT)), pf.read_bytes()
        assert_true(raw_ps.startswith(b"\xef\xbb\xbf"), f"{rel}: UTF-8 with BOM")
        assert_true(_is_crlf(raw_ps), f"{rel}: CRLF line endings")
        if ps_exe:
            env = os.environ.copy()
            env["DOTFILES_PS1_CHECK"] = str(pf)
            cmd = "$t=$null;$e=$null;$null=[System.Management.Automation.Language.Parser]::ParseFile($env:DOTFILES_PS1_CHECK,[ref]$t,[ref]$e);exit @($e).Count"
            assert_true(
                subprocess.run(
                    [ps_exe, "-NoProfile", "-Command", cmd],
                    capture_output=True,
                    env=env,
                ).returncode
                == 0,
                f"{rel}: parses without errors",
            )


def _validate_text_and_lua_files(repo_files: list, assert_true):
    for nf in [
        p
        for p in repo_files
        if p.suffix
        in {".md", ".json", ".jsonc", ".mjs", ".lua", ".yml", ".yaml", ".toml"}
        or p.name in {".gitignore", ".gitattributes"}
    ]:
        rel, raw_nf = to_slash(nf.relative_to(REPO_ROOT)), nf.read_bytes()
        valid_utf8_no_bom = not raw_nf.startswith(
            (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")
        )
        if valid_utf8_no_bom:
            try:
                raw_nf.decode("utf-8")
            except UnicodeDecodeError:
                valid_utf8_no_bom = False
        assert_true(valid_utf8_no_bom, f"{rel}: UTF-8 without BOM")
        assert_true(b"\r" not in raw_nf, f"{rel}: LF line endings (no CR)")
        if nf.suffix == ".json":
            try:
                json.loads(raw_nf.decode("utf-8"))
                assert_true(True, f"{rel}: JSON parses cleanly")
            except ValueError as exc:
                assert_true(False, f"{rel}: JSON syntax error: {exc}")

    lua_files = [p for p in repo_files if p.suffix == ".lua"]
    lua_rels = {
        p: to_slash(p.relative_to(REPO_ROOT))
        if is_subpath(p, REPO_ROOT)
        else to_slash(p)
        for p in lua_files
    }
    nvim_exe = shutil.which("nvim")
    luajit_exe = shutil.which("luajit")
    luac_exe = shutil.which("luac")
    if lua_files:
        if nvim_exe:
            env = os.environ.copy()
            env["DOTFILES_LUA_FILES"] = json.dumps([str(p) for p in lua_files])
            cmd = (
                "lua local files = vim.json.decode(vim.env.DOTFILES_LUA_FILES); "
                "for _, f in ipairs(files) do local chunk, err = loadfile(f); "
                "if not chunk then vim.api.nvim_err_writeln(tostring(err)); "
                "vim.cmd('cquit 1') end end"
            )
            res = subprocess.run(
                [nvim_exe, "--headless", "-u", "NONE", "-c", cmd, "-c", "qa!"],
                capture_output=True,
                env=env,
            )
            assert_true(res.returncode == 0, "Lua files load cleanly (nvim loadfile)")
        elif luajit_exe:
            for lf in lua_files:
                env = os.environ.copy()
                env["DOTFILES_LUA_FILE"] = str(lf)
                res = subprocess.run(
                    [
                        luajit_exe,
                        "-e",
                        "assert(loadfile(os.getenv('DOTFILES_LUA_FILE')))",
                    ],
                    capture_output=True,
                    env=env,
                )
                assert_true(res.returncode == 0, f"{lua_rels[lf]}: Lua syntax is valid")
        elif luac_exe:
            for lf in lua_files:
                res = subprocess.run([luac_exe, "-p", str(lf)], capture_output=True)
                assert_true(res.returncode == 0, f"{lua_rels[lf]}: Lua syntax is valid")
        else:
            print("[SKIP] Lua syntax check skipped (nvim/luajit/luac not in PATH)")

    nvim_dir = REPO_ROOT / "nvim"
    stylua_cfg = nvim_dir / "stylua.toml"
    stylua_exe = shutil.which("stylua")
    if stylua_exe and stylua_cfg.is_file() and nvim_dir.is_dir():
        res = subprocess.run(
            [stylua_exe, "--check", "--config-path", str(stylua_cfg), str(nvim_dir)],
            capture_output=True,
        )
        assert_true(res.returncode == 0, "nvim Lua files pass stylua --check")
    elif lua_files:
        print("[SKIP] stylua --check skipped (stylua not in PATH)")


def _validate_portability_and_secrets(repo_files: list, assert_true):
    print("\n== Portability & secrets ==")
    portable = True
    secrets_clean = True
    for rf in repo_files:
        rel = to_slash(rf.relative_to(REPO_ROOT))
        try:
            raw_rf = rf.read_bytes()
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


def _validate_git_exec_modes(repo_files: list, setup_py: Path, assert_true):
    print("\n== Git executable permissions ==")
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
        print("[SKIP] Git mode check skipped")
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
            print(f"[SKIP] {rel}: not tracked by git (mode check skipped)")
            continue
        assert_true(modes[rel] == "100755", f"{rel}: git mode is 100755")


def _validate_encodings_and_git(repo_files: list, assert_true):
    print("\n== Scripts & encodings ==")
    setup_py = REPO_ROOT / "setup.py"
    assert_true(setup_py.is_file(), "setup.py exists")
    _validate_python_files(repo_files, setup_py, assert_true)
    _validate_shell_and_ps1(repo_files, assert_true)
    _validate_text_and_lua_files(repo_files, assert_true)
    _validate_portability_and_secrets(repo_files, assert_true)
    _validate_git_exec_modes(repo_files, setup_py, assert_true)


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
    dot_root = REPO_ROOT / "dotagents"
    skill_names = _validate_skills(dot_root, assert_true)
    _validate_rules(dot_root, assert_true)
    _validate_dotagents_docs(dot_root, skill_names, assert_true)
    _validate_manifests(dot_root, assert_true, skill_names)
    _validate_repo_docs_and_structure(assert_true)
    _validate_encodings_and_git(repo_files, assert_true)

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
        raw_list = raw if isinstance(raw, list) else [raw]
        mods = []
        for item in raw_list:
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
        opts = {
            "skip_claude": bool(data.get("skip_claude", False)),
            "skip_hook": bool(data.get("skip_hook", False)),
        }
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


def show_help():
    lines = [
        "setup - cross-platform dotfiles setup, update, and validation",
        "",
        "Usage:",
        "  ./setup                          Interactive module selection and apply",
        "  ./setup --all                    Apply all modules without prompt (-a)",
        "  ./setup nvim                     Apply specific module(s) by name",
        "  ./setup dotagents nvim           Apply multiple modules",
        "  ./setup --modules dotagents,nvim Apply comma-separated modules (-m)",
        "  ./setup --profile <name>         Switch dotagents model profile (default, worker-max, local-max, worker-local, auto)",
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
    ] + [f"  - {m['name']:<12} {m['desc']}" for m in MODULES]
    print("\n".join(lines))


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
    opts["profile"] = ""
    raw_tokens, pos_only, i = [], False, 0
    while i < len(argv):
        arg = argv[i]
        if pos_only:
            raw_tokens.append(arg)
        elif arg == "--":
            pos_only = True
        elif arg in BOOL_FLAGS:
            opts[BOOL_FLAGS[arg]] = True
        elif arg in ("--modules", "-m", "-Modules"):
            if i + 1 >= len(argv):
                print(f"Missing value for {arg}", file=sys.stderr)
                return None, None, 1
            i += 1
            raw_tokens.append(argv[i])
        elif re.match(r"^(--modules|-m|-Modules)=", arg):
            raw_tokens.append(arg.split("=", 1)[1])
        elif arg in ("--profile", "-Profile"):
            if i + 1 >= len(argv) or not argv[i + 1].strip():
                print(f"Missing value for {arg}", file=sys.stderr)
                return None, None, 1
            i += 1
            opts["profile"] = argv[i].strip()
        elif re.match(r"^(--profile|-Profile)=", arg):
            val = arg.split("=", 1)[1].strip()
            if not val:
                print(f"Missing value for {arg.split('=', 1)[0]}", file=sys.stderr)
                return None, None, 1
            opts["profile"] = val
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
            or bool(opts.get("profile"))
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
    if opts.get("profile"):
        child_args.extend(["--profile", opts["profile"]])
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


def main(argv: list) -> int:
    opts, raw_tokens, parse_err = _parse_cli_args(argv)
    if parse_err is not None:
        return parse_err

    if opts["help"]:
        show_help()
        return 0
    if opts["test"]:
        test_conflicts = [
            flag
            for key, flag in CANONICAL_FLAGS.items()
            if key not in {"help", "test"} and opts[key]
        ]
        if opts.get("profile"):
            test_conflicts.append("--profile")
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

    flag_err = _validate_cli_flags(opts, raw_tokens)
    if flag_err is not None:
        return flag_err
    if opts["validate"]:
        return run_validate(opts["skip_global"])

    explicit = None
    if opts["all"]:
        explicit = list(MODULE_MAP)
    elif raw_tokens:
        try:
            explicit = resolve_modules(raw_tokens)
            if not explicit:
                print("No valid modules specified.", file=sys.stderr)
                return 1
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    if (
        is_linked_git_worktree()
        and (not opts["check"])
        and (not opts["allow_worktree"])
    ):
        print(
            f"[ERROR] Refusing to apply global links/configs from a linked git worktree ({REPO_ROOT}). Run from the main checkout or pass --allow-worktree.",
            file=sys.stderr,
        )
        return 1

    if opts["update"]:
        return _run_update_mode(opts, explicit, raw_tokens)

    if is_linked_git_worktree() and (not opts["check"]):
        print(
            f"[WARN] Running setup from a linked git worktree ({REPO_ROOT}); global links and configs will point to this worktree.",
            file=sys.stderr,
        )

    found_saved, saved, saved_opts = read_saved_state()
    effective_skip_claude = (
        True
        if opts["skip_claude"]
        else (False if opts["no_skip_claude"] else saved_opts["skip_claude"])
    )
    effective_skip_hook = (
        True
        if opts["skip_hook"]
        else (False if opts["no_skip_hook"] else saved_opts["skip_hook"])
    )

    if opts.get("profile") and explicit is None and not opts["sync_saved"]:
        explicit = ["dotagents"]

    is_full_selection = opts["all"] or (
        explicit is None and not opts["sync_saved"] and not opts["check"]
    )
    is_explicit_subset = (explicit is not None) and (not opts["all"])

    selected_modules, selection_err = _resolve_selection(
        opts, found_saved, saved, explicit
    )
    if selected_modules is None:
        return selection_err

    home, all_rows, all_ok, succeeded_modules = get_home_dir(), [], True, []

    for mod in selected_modules:
        if mod == "dotagents" and opts.get("profile"):
            ok, rows = sync_dotagents(
                home,
                opts["check"],
                effective_skip_claude,
                profile_override=opts["profile"],
            )
        else:
            ok, rows = MODULE_MAP[mod]["sync"](
                home, opts["check"], effective_skip_claude
            )
        all_rows.extend(rows)
        all_ok = all_ok and ok
        if ok:
            succeeded_modules.append(mod)

    if not opts["check"]:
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
                    write_saved_state(
                        to_save, effective_skip_claude, effective_skip_hook
                    )
                except OSError as exc:
                    print(
                        f"[ERROR] Failed to write {STATE_FILE}: {exc}",
                        file=sys.stderr,
                    )
                    all_ok = False
        _sync_git_hooks_path(opts, effective_skip_hook, succeeded_modules)

    print_table(
        f"Dotfiles setup summary ({'check-only' if opts['check'] else 'apply'}) - modules: {', '.join(selected_modules)}",
        all_rows,
    )
    if opts["check"] and any(r[2] == "[PENDING]" for r in all_rows):
        return 1
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
