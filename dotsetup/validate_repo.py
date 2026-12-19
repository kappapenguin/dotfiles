"""Repository file validation: Python, shell, PS1, Lua, and text encodings."""

import ast
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import audit, runtime
from .astcheck import (
    _check_python_ast_hygiene,
    _finalize_python_group_hygiene,
)
from .bytesio import (
    _assert_utf8_no_bom_lf,
    _is_crlf,
    _read_cached_bytes,
    has_any_bom_bytes,
    has_bom_bytes,
    has_wide_bom_bytes,
)
from .jsonc import remove_jsonc_extras, strict_json_loads
from .paths import _shell_files, repo_rel
from .toolchain import _which_cached

_VALIDATION_WORKERS = max(4, min(8, os.cpu_count() or 4))
_BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".webp",
    ".pdf",
    ".zip",
    ".gz",
    ".tgz",
    ".bz2",
    ".xz",
    ".7z",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".bin",
    ".dat",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
    ".mp3",
    ".mp4",
    ".mov",
}
LUA_SYNTAX_SCRIPT = (
    "local ok = true "
    "for f in (os.getenv('DOTFILES_LUA_FILES') or ''):gmatch('[^\\r\\n]+') do "
    "local chunk, err = loadfile(f) "
    "if not chunk then ok = false io.stderr:write(tostring(err) .. '\\n') end end "
    "if not ok then os.exit(1) end"
)


def _is_core_group_rel(rel_py: str) -> bool:
    return rel_py == "setup.py" or rel_py.startswith("dotsetup/")


def _validate_python_files(
    repo_files: list, setup_py, assert_true, raw_cache: dict = None
):
    py_files = [p for p in repo_files if p.suffix.lower() == ".py"]
    if setup_py.is_file() and setup_py not in py_files:
        py_files.insert(0, setup_py)
    group = None
    for pyf in py_files:
        rel_py = repo_rel(pyf)
        raw_py = _read_cached_bytes(pyf, raw_cache)
        _assert_utf8_no_bom_lf(
            raw_py,
            assert_true,
            f"{rel_py}: UTF-8 without BOM",
            f"{rel_py}: LF line endings (no CR)",
            require_utf8=True,
        )
        try:
            source_py = raw_py.decode("utf-8")
            tree = ast.parse(source_py, filename=str(pyf), feature_version=(3, 12))
            assert_true(True, f"{rel_py}: compiles without syntax errors")
            if _is_core_group_rel(rel_py):
                if group is None:
                    group = {"entries": []}
                _check_python_ast_hygiene(
                    pyf, tree, assert_true, source_text=source_py, group=group
                )
            else:
                _check_python_ast_hygiene(pyf, tree, assert_true, source_text=source_py)
        except (SyntaxError, UnicodeDecodeError, ValueError) as exc:
            assert_true(False, f"{rel_py}: syntax/encoding error: {exc}")
    if group is not None:
        _finalize_python_group_hygiene(group, assert_true)


def _is_valid_utf8(raw: bytes, with_bom: bool = False) -> bool:
    if with_bom:
        if not has_bom_bytes(raw):
            return False
        body = raw[len(runtime.BOM_BYTES) :]
    else:
        if has_any_bom_bytes(raw):
            return False
        body = raw
    try:
        body.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _validate_cmd_files(repo_files: list, assert_true, raw_cache: dict = None):
    setup_cmd = runtime.repo_root() / "setup.cmd"
    assert_true(setup_cmd.is_file(), "setup.cmd exists")
    cmd_files = [
        p for p in repo_files if p.suffix.lower() in (".cmd", ".bat") and p.is_file()
    ]
    if setup_cmd.is_file() and setup_cmd not in cmd_files:
        cmd_files.insert(0, setup_cmd)
    for cf in cmd_files:
        rel = repo_rel(cf)
        raw = _read_cached_bytes(cf, raw_cache)
        assert_true(not has_any_bom_bytes(raw), f"{rel}: UTF-8 without BOM")
        assert_true(_is_valid_utf8(raw), f"{rel}: valid UTF-8 decoding")
        assert_true(_is_crlf(raw), f"{rel}: CRLF line endings")


def _run_checked_tool(cmd: list, **kwargs) -> tuple:
    try:
        res = runtime.subprocess_mod().run(cmd, capture_output=True, **kwargs)
    except OSError as exc:
        return None, str(exc)
    raw_err = res.stderr
    if isinstance(raw_err, bytes):
        err = raw_err.decode("utf-8", errors="replace").strip()
    else:
        err = (raw_err or "").strip()
    return res, err


def _check_shell_batch(checker: str, items: list, assert_true):
    name = Path(checker).name
    if len(items) == 1:
        sf, rel = items[0]
        res, err = _run_checked_tool([checker, "-n", str(sf)])
        ok = res is not None and res.returncode == 0
        assert_true(
            ok, runtime.label_with_detail(f"{rel}: passes {name} -n", "" if ok else err)
        )
        return
    # Batch syntax checks in a single shell invocation; report per-file status.
    script = 'for f in "$@"; do if "$0" -n "$f" 2>/dev/null; then printf "OK\\t%s\\n" "$f"; else printf "FAIL\\t%s\\n" "$f"; fi; done'
    res, err = _run_checked_tool(
        [checker, "-c", script, checker] + [str(sf) for sf, _ in items],
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    statuses = {}
    for line in (res.stdout if res is not None else "").splitlines():
        if "\t" in line:
            st, path_str = line.split("\t", 1)
            statuses[path_str] = st == "OK"
    for sf, rel in items:
        ok = res is not None and res.returncode == 0 and statuses.get(str(sf), False)
        detail = (
            ""
            if ok
            else (
                err
                if (res is None or res.returncode != 0 or str(sf) not in statuses)
                else ""
            )
        )
        assert_true(ok, runtime.label_with_detail(f"{rel}: passes {name} -n", detail))


def _validate_shell_files(repo_files: list, assert_true, raw_cache: dict = None):
    sh_exe = runtime.core().find_posix_sh()
    bash_exe = runtime.core().find_posix_bash()
    shell_files = _shell_files(repo_files)
    assert_true(len(shell_files) > 0, f"Found {len(shell_files)} shell/hook files")
    shell_batches = {}
    for sf in shell_files:
        rel = repo_rel(sf)
        raw = _read_cached_bytes(sf, raw_cache)
        _assert_utf8_no_bom_lf(
            raw,
            assert_true,
            f"{rel}: UTF-8 without BOM",
            f"{rel}: LF line endings (no CR)",
            require_utf8=True,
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
    res, err = _run_checked_tool(
        [ps_exe, "-NoProfile", "-Command", cmd],
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    ps_statuses = {}
    for line in (res.stdout if res is not None else "").splitlines():
        if "\t" in line:
            st, path_str = line.split("\t", 1)
            ps_statuses[path_str] = st.strip().lower() == "true"
    for pf, rel in ps1_to_parse:
        ok = res is not None and res.returncode == 0 and ps_statuses.get(str(pf), False)
        detail = (
            ""
            if ok
            else (
                err
                if (res is None or res.returncode != 0 or str(pf) not in ps_statuses)
                else ""
            )
        )
        assert_true(
            ok, runtime.label_with_detail(f"{rel}: parses without errors", detail)
        )


def _validate_ps1_files(repo_files: list, assert_true, raw_cache: dict = None):
    ps_exe = (
        runtime.shutil_mod().which("powershell.exe") if runtime.is_windows() else None
    )
    ps1_files = [p for p in repo_files if p.suffix.lower() == ".ps1"]
    ps1_to_parse = []
    for pf in ps1_files:
        rel = repo_rel(pf)
        raw_ps = _read_cached_bytes(pf, raw_cache)
        assert_true(has_bom_bytes(raw_ps), f"{rel}: UTF-8 with BOM")
        assert_true(
            _is_valid_utf8(raw_ps, with_bom=True), f"{rel}: valid UTF-8 decoding"
        )
        assert_true(_is_crlf(raw_ps), f"{rel}: CRLF line endings")
        if ps_exe:
            ps1_to_parse.append((pf, rel))
    if ps1_to_parse and ps_exe:
        _parse_ps1_files(ps1_to_parse, ps_exe, assert_true)


def _validate_shell_and_ps1(repo_files: list, assert_true, raw_cache: dict = None):
    _validate_cmd_files(repo_files, assert_true, raw_cache=raw_cache)
    _validate_shell_files(repo_files, assert_true, raw_cache=raw_cache)
    _validate_ps1_files(repo_files, assert_true, raw_cache=raw_cache)


def _pick_lua_tool():
    for name in ("luajit", "nvim", "luac"):
        exe = _which_cached(name)
        if exe:
            return name, exe
    return None, None


def _validate_lua_files(lua_files: list) -> list:
    if not lua_files:
        return []
    paths = [str(p) for p in lua_files]
    count = len(paths)
    env = os.environ.copy()
    lua_tool, lua_tool_exe = _pick_lua_tool()
    if lua_tool == "luajit":
        env["DOTFILES_LUA_FILES"] = "\n".join(paths)
        cmd, label = (
            [lua_tool_exe, "-e", LUA_SYNTAX_SCRIPT],
            f"Lua files load cleanly (luajit, {count} files)",
        )
    elif lua_tool == "nvim":
        env["DOTFILES_LUA_FILES"] = json.dumps(paths)
        nvim_cmd = (
            "lua local ok = true; local files = vim.json.decode(vim.env.DOTFILES_LUA_FILES); "
            "for _, f in ipairs(files) do local chunk, err = loadfile(f); "
            "if not chunk then ok = false; vim.api.nvim_err_writeln(tostring(err)) end end; "
            "if not ok then vim.cmd('cquit 1') end"
        )
        cmd, label = (
            [lua_tool_exe, "--headless", "-u", "NONE", "-c", nvim_cmd, "-c", "qa!"],
            "Lua files load cleanly (nvim loadfile)",
        )
    elif lua_tool == "luac":
        cmd, label = (
            [lua_tool_exe, "-p", *paths],
            f"Lua files parse cleanly (luac -p, {count} files)",
        )
    else:
        return [
            ("print", "[SKIP] Lua syntax check skipped (nvim/luajit/luac not in PATH)")
        ]
    res, err = _run_checked_tool(cmd, env=env)
    ok = res is not None and res.returncode == 0
    return [("assert", ok, runtime.label_with_detail(label, "" if ok else err))]


def _run_stylua_check(lua_files: list, stylua_exe, stylua_cfg, nvim_dir) -> list:
    if stylua_exe and stylua_cfg.is_file() and nvim_dir.is_dir():
        res, err = _run_checked_tool(
            [stylua_exe, "--check", "--config-path", str(stylua_cfg), str(nvim_dir)]
        )
        ok = res is not None and res.returncode == 0
        msg = runtime.label_with_detail(
            "nvim Lua files pass stylua --check", "" if ok else err
        )
        return [("assert", ok, msg)]
    if lua_files:
        return [("print", "[SKIP] stylua --check skipped (stylua not in PATH)")]
    return []


def _validated_elsewhere(path, shell_paths: set) -> bool:
    return path in shell_paths or path.suffix.lower() in {".py", ".cmd", ".bat", ".ps1"}


def _looks_binary(path, raw: bytes) -> bool:
    if path.suffix.lower() in _BINARY_SUFFIXES:
        return True
    if has_wide_bom_bytes(raw):
        return False
    return b"\x00" in raw


def _validate_structured_text(nf, raw_nf: bytes, rel: str, assert_true):
    suffix = nf.suffix.lower()
    if suffix == ".json":
        try:
            strict_json_loads(raw_nf.decode("utf-8"))
            assert_true(True, f"{rel}: JSON parses cleanly")
        except ValueError as exc:
            assert_true(False, f"{rel}: JSON syntax error: {exc}")
    elif suffix == ".jsonc":
        try:
            cleaned = remove_jsonc_extras(raw_nf.decode("utf-8"))
            strict_json_loads(cleaned)
            assert_true(True, f"{rel}: JSONC parses cleanly")
        except ValueError as exc:
            assert_true(False, f"{rel}: JSONC syntax error: {exc}")


def _validate_text_files(repo_files: list, assert_true, raw_cache: dict = None):
    shell_paths = set(_shell_files(repo_files))
    for nf in repo_files:
        if _validated_elsewhere(nf, shell_paths):
            continue
        raw_nf = _read_cached_bytes(nf, raw_cache)
        if _looks_binary(nf, raw_nf):
            continue
        rel = repo_rel(nf)
        _assert_utf8_no_bom_lf(
            raw_nf,
            assert_true,
            f"{rel}: UTF-8 without BOM",
            f"{rel}: LF line endings (no CR)",
        )
        _validate_structured_text(nf, raw_nf, rel, assert_true)


def _emit_validation_events(events: list, assert_true, printer):
    for item in events:
        if item[0] == "assert":
            assert_true(item[1], item[2])
        else:
            printer(item[1])


def _preload_repo_bytes(repo_files: list) -> dict:
    """Read every repo file once, in parallel, so validation stages share the cache."""
    raw_cache = {}

    def _read_one(path):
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
    cache = {
        "raw": _preload_repo_bytes(repo_files),
        "text": {},
        "models": {},
        "local_models": {},
        "mcp": {},
        "defaults": {},
        "always_on": {},
        "which": {},
        "win_env": runtime.UNSET,
    }
    runtime.set_validation_cache(cache)
    return cache


def _end_validation_cache():
    runtime.set_validation_cache(None)


def _resolve_raw_cache(repo_files: list, raw_cache):
    if raw_cache is None and runtime.validation_cache() is not None:
        raw_cache = runtime.validation_cache()["raw"]
    elif (
        isinstance(raw_cache, dict)
        and isinstance(raw_cache.get("raw"), dict)
        and "text" in raw_cache
    ):
        raw_cache = raw_cache["raw"]
    if raw_cache is None:
        raw_cache = _preload_repo_bytes(repo_files)
    return raw_cache


def _run_buffered_stage(fn):
    events = []

    def _buf_assert(cond: bool, msg: str):
        events.append(("assert", cond, msg))

    def _buf_print(msg: str):
        events.append(("print", msg))

    fn(_buf_assert, _buf_print)
    return events


def _validate_encodings_and_git(repo_files: list, assert_true, raw_cache: dict = None):
    print("\n== Scripts & encodings ==")
    root = runtime.repo_root()
    setup_py = root / "setup.py"
    assert_true(setup_py.is_file(), "setup.py exists")
    raw_cache = _resolve_raw_cache(repo_files, raw_cache)
    lua_files = [p for p in repo_files if p.suffix.lower() == ".lua"]
    nvim_dir = root / "nvim"
    stylua_cfg = nvim_dir / "stylua.toml"
    stylua_exe = runtime.core()._find_stylua()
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
        lambda a, p: audit._validate_portability_and_secrets(
            repo_files, a, raw_cache=raw_cache, printer=p
        ),
        lambda a, p: audit._validate_git_exec_modes(repo_files, setup_py, a, printer=p),
        lambda a, p: audit._validate_git_tracked_forbidden_paths(a, printer=p),
    ]
    with ThreadPoolExecutor(max_workers=min(_VALIDATION_WORKERS, len(stages))) as pool:
        futures = [pool.submit(_run_buffered_stage, st) for st in stages]
        for fut in futures:
            for ev in fut.result():
                if ev[0] == "assert":
                    assert_true(ev[1], ev[2])
                else:
                    print(ev[1])
