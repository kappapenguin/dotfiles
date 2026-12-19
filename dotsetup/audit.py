"""Portability, secret scanning, and git executable-mode audits."""

from . import runtime
from .bytesio import (
    UTF16_BOM_BYTES,
    UTF32_BOM_BYTES,
    _read_cached_bytes,
)
from .paths import _shell_files, repo_rel


_MAX_STATE_SCAN_BYTES = 16 * 1024 * 1024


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
