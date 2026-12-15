"""Portability, secret scanning, and git executable-mode audits."""

from . import runtime
from .bytesio import _read_cached_bytes
from .paths import _shell_files, repo_rel


def _decode_text_for_scan(raw: bytes):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if b"\x00" in raw:
        return None
    return raw.decode("utf-8-sig")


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

    handoff = runtime.repo_root() / "HANDOFF.md"
    if handoff.is_file():
        try:
            handoff_content = _decode_text_for_scan(handoff.read_bytes())
        except Exception as exc:
            assert_true(False, f"Could not read HANDOFF.md: {exc}")
            secrets_clean = False
        else:
            if handoff_content is not None and any(
                pat.search(handoff_content) for pat in runtime.SECRET_PATTERNS
            ):
                assert_true(False, "Potential secret or token in HANDOFF.md")
                secrets_clean = False
    assert_true(portable, f"No hardcoded machine/user paths in {len(repo_files)} files")
    assert_true(secrets_clean, f"No leaked secrets/tokens in {len(repo_files)} files")


def _validate_git_exec_modes(repo_files: list, setup_py, assert_true, printer=print):
    printer("\n== Git executable permissions ==")
    root = runtime.repo_root()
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
