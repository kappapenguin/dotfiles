"""Portability, secret scanning, and git executable-mode audits."""

import re

from . import runtime
from .bytesio import (
    UTF16_BOM_BYTES,
    UTF32_BOM_BYTES,
    _read_cached_bytes,
)
from .paths import LOCAL_UNTRACKED_DIRS, _shell_files, repo_rel


_MAX_STATE_SCAN_BYTES = 16 * 1024 * 1024
_FORBIDDEN_TRACKED_DIRS = LOCAL_UNTRACKED_DIRS
_FORBIDDEN_TRACKED_NAMES = frozenset(
    {".env", ".env.local", "id_rsa", "id_ed25519"}
)
_FORBIDDEN_TRACKED_ENV_RE = re.compile(r"^\.env\.[^/]+\.local$")
_FORBIDDEN_TRACKED_SUFFIXES = (".pem", ".key")


def _is_forbidden_tracked_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False
    if any(part.lower() in _FORBIDDEN_TRACKED_DIRS for part in parts):
        return True
    name = parts[-1].lower()
    if name in _FORBIDDEN_TRACKED_NAMES:
        return True
    if _FORBIDDEN_TRACKED_ENV_RE.match(name):
        return True
    return name.endswith(_FORBIDDEN_TRACKED_SUFFIXES)


def _decode_text_for_scan(raw: bytes):
    if raw.startswith(UTF32_BOM_BYTES):
        return raw.decode("utf-32")
    if raw.startswith(UTF16_BOM_BYTES):
        return raw.decode("utf-16")
    if b"\x00" in raw:
        return None
    return raw.decode("utf-8-sig")


def _state_scan_files(state_dir):
    try:
        entries = sorted(state_dir.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.is_symlink():
            continue
        if entry.is_dir():
            yield from _state_scan_files(entry)
        elif entry.is_file():
            yield entry


def _validate_portability_and_secrets(
    repo_files: list, assert_true, raw_cache: dict = None, printer=print
):
    printer("\n== Portability & secrets ==")
    portable = True
    secrets_clean = True
    for rf in repo_files:
        rel = repo_rel(rf)
        try:
            raw_rf = _read_cached_bytes(rf, raw_cache)
            content = _decode_text_for_scan(raw_rf)
        except Exception as exc:
            assert_true(False, f"Could not read {rel}: {exc}")
            portable = False
            continue
        if content is None:
            continue
        if runtime.PORTABILITY_PATH_RE.search(content):
            assert_true(False, f"Hardcoded machine path in {rel}")
            portable = False
        if any(pat.search(content) for pat in runtime.SECRET_PATTERNS):
            assert_true(False, f"Potential secret or token in {rel}")
            secrets_clean = False

    for state_dir_name in (".handoff", ".reports"):
        state_dir = runtime.repo_root() / state_dir_name
        if state_dir.is_symlink() or not state_dir.is_dir():
            continue
        for state_file in _state_scan_files(state_dir):
            rel_state = repo_rel(state_file)
            try:
                with state_file.open("rb") as fh:
                    raw_state = fh.read(_MAX_STATE_SCAN_BYTES + 1)
                if len(raw_state) > _MAX_STATE_SCAN_BYTES:
                    raise ValueError("file exceeds 16 MiB secret-scan limit")
                state_content = _decode_text_for_scan(raw_state)
            except Exception as exc:
                assert_true(False, f"Could not read {rel_state}: {exc}")
                secrets_clean = False
            else:
                if state_content is not None and any(
                    pat.search(state_content) for pat in runtime.SECRET_PATTERNS
                ):
                    assert_true(False, f"Potential secret or token in {rel_state}")
                    secrets_clean = False
    assert_true(portable, f"No hardcoded machine/user paths in {len(repo_files)} files")
    assert_true(secrets_clean, f"No leaked secrets/tokens in {len(repo_files)} files")


def _validate_git_exec_modes(repo_files: list, setup_py, assert_true, printer=print):
    printer("\n== Git executable permissions ==")
    exec_targets = {repo_rel(p) for p in _shell_files(repo_files)}
    if setup_py.is_file():
        exec_targets.add("setup.py")
    target_list = sorted(exec_targets)
    res = runtime.core()._run_git(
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


def _validate_git_tracked_forbidden_paths(assert_true, printer=print):
    printer("\n== Git tracked forbidden paths ==")
    res = runtime.core()._run_git(
        ["-c", "core.quotepath=false", "ls-files", "-z", "--cached"],
        capture_output=True,
    )
    if res is None:
        printer("[SKIP] Git tracked forbidden-path check skipped")
        return
    if res.returncode != 0:
        err = res.stderr
        if isinstance(err, bytes):
            err = err.decode("utf-8", errors="replace")
        detail = (err or "").strip() or f"exit code {res.returncode}"
        assert_true(False, f"git ls-files -z --cached failed ({detail})")
        return
    stdout = res.stdout or b""
    if isinstance(stdout, str):
        tracked = [p for p in stdout.split("\x00") if p]
    else:
        tracked = [
            raw.decode("utf-8", errors="surrogateescape")
            for raw in stdout.split(b"\x00")
            if raw
        ]
    forbidden = sorted(p for p in tracked if _is_forbidden_tracked_path(p))
    for rel in forbidden:
        assert_true(False, f"Forbidden tracked/staged path: {rel}")
    assert_true(
        not forbidden,
        f"No forbidden tracked/staged paths in {len(tracked)} files",
    )
