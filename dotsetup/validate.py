"""Repository and global validation entry point."""

from . import registry, runtime, validate_docs, validate_repo
from .bytesio import _read_cached_bytes, has_any_bom_bytes, has_bom
from .jsonc import strict_json_loads
from .manifests import (
    load_dotagents_defaults,
    load_dotagents_local_models,
    load_dotagents_local_prompts,
    load_dotagents_mcp,
    load_dotagents_models,
)
from .targets import _build_local_opencode_mode_text, _build_opencode_mode_text


def _validate_manifest_absence(agents_dir, assert_true):
    assert_true(
        not (agents_dir / "rules.json").is_file(),
        "No rules.json manifest: rules are scanned from rules/*.md",
    )
    assert_true(
        not (agents_dir / "hooks").exists(),
        "No hooks directory under dotagents/.agents",
    )


def _validate_models_manifest(dot_root, assert_true):
    label = "dotagents/.agents/models.json"
    models_path = dot_root / ".agents" / "models.json"
    assert_true(models_path.is_file(), f"Local models manifest exists: {label}")
    if not models_path.is_file():
        return
    models_obj, models_err = load_dotagents_models(dot_root)
    assert_true(
        not models_err,
        runtime.label_with_detail(f"{label} is valid", models_err),
    )
    if models_obj is None:
        return
    text = _build_opencode_mode_text(models_obj)
    assert_true(text.endswith("\n"), "Generated mode ends with LF")
    assert_true("- **Mode policy**:" in text, "Generated mode includes mode policy")


def _validate_mcp_manifest(dot_root, assert_true):
    label = "dotagents/.agents/mcp.json"
    mcp_path = dot_root / ".agents" / "mcp.json"
    assert_true(mcp_path.is_file(), f"Local MCP manifest exists: {label}")
    if not mcp_path.is_file():
        return
    mcp_obj, mcp_err = load_dotagents_mcp(dot_root)
    assert_true(not mcp_err, runtime.label_with_detail(f"{label} is valid", mcp_err))
    return mcp_obj if not mcp_err and isinstance(mcp_obj, dict) else None


def _validate_defaults_manifest(dot_root, assert_true):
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
    ml_cfg = runtime.repo_root() / "nvim" / ".markdownlint.json"
    assert_true(
        ml_cfg.is_file(), "Neovim markdownlint config exists: nvim/.markdownlint.json"
    )
    if not ml_cfg.is_file():
        return
    try:
        cache = runtime.validation_cache()
        raw_cache = cache["raw"] if cache is not None else None
        raw = _read_cached_bytes(ml_cfg, raw_cache)
        valid = not has_any_bom_bytes(raw)
        if valid:
            parsed = strict_json_loads(raw.decode("utf-8"))
            valid = isinstance(parsed, dict)
    except Exception:
        valid = False
    assert_true(valid, "nvim/.markdownlint.json is valid UTF-8 JSON without BOM")


def _validate_local_models_manifest(dot_root, assert_true, mcp_obj: dict = None):
    label = "dotagents/.agents/local-mode-models.template.json"
    path = dot_root / ".agents" / "local-mode-models.template.json"
    if not path.is_file():
        return
    obj, err = load_dotagents_local_models(dot_root)
    assert_true(not err, runtime.label_with_detail(f"{label} is valid", err))
    if obj is not None:
        text = _build_local_opencode_mode_text(obj)
        assert_true(text.endswith("\n"), "Generated local mode ends with LF")
        assert_true(
            "- **Orchestrator slot**:" in text, "Generated local mode has orchestrator"
        )
        if isinstance(mcp_obj, dict):
            defined_mcp = set(mcp_obj)
            for srv in (obj.get("runtime") or {}).get("mcp_servers") or []:
                assert_true(
                    srv in defined_mcp,
                    f"{label} runtime.mcp_servers entry '{srv}' exists in mcp.json",
                )
    _prompts, perr = load_dotagents_local_prompts(dot_root)
    assert_true(
        not perr, runtime.label_with_detail("Local prompts resolve cleanly", perr)
    )
    for launcher in ("local-dev.sh", "local-dev.ps1"):
        assert_true(
            (dot_root / launcher).is_file(),
            f"Local launcher exists: dotagents/{launcher}",
        )


def _validate_manifests(dot_root, assert_true):
    print("\n== Local manifests ==")
    _validate_manifest_absence(dot_root / ".agents", assert_true)
    _validate_models_manifest(dot_root, assert_true)
    mcp_obj = _validate_mcp_manifest(dot_root, assert_true)
    _validate_local_models_manifest(dot_root, assert_true, mcp_obj=mcp_obj)
    _validate_defaults_manifest(dot_root, assert_true)
    _validate_markdownlint_config(assert_true)


def _validate_global_wiring(assert_true, skip_global: bool):
    print("\n== Global wiring ==")
    state_path = runtime.state_file()
    if skip_global:
        print("[SKIP] Global wiring checks skipped (--skip-global)")
        return
    if not state_path.is_file():
        print("[SKIP] .dotfiles-state.json not present yet (run ./setup)")
        return
    assert_true(not has_bom(state_path), ".dotfiles-state.json has no BOM")
    found_state, saved_mods, saved_opts = registry.read_saved_state()
    assert_true(found_state, ".dotfiles-state.json has valid modules")
    if saved_opts.get("skip_hook"):
        print("[SKIP] git core.hooksPath check skipped (skip_hook)")
    else:
        hp = runtime.core()._run_git(
            ["config", "--local", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
        )
        if hp is not None:
            assert_true(
                hp.stdout.strip() == ".githooks",
                "git config --local core.hooksPath is .githooks",
            )
    home = runtime.core().get_home_dir()
    for mod in saved_mods:
        runtime.module_map()[mod]["validate"](home, assert_true, saved_opts)


def _run_repo_validations(dot_root, repo_files, val_cache, assert_true):
    skill_names = validate_docs._validate_skills(dot_root, assert_true)
    validate_docs._validate_rules(dot_root, assert_true)
    validate_docs._validate_dotagents_docs(dot_root, skill_names, assert_true)
    _validate_manifests(dot_root, assert_true)
    validate_docs._validate_repo_docs_and_structure(assert_true)
    validate_repo._validate_encodings_and_git(
        repo_files, assert_true, raw_cache=val_cache["raw"]
    )


def run_validate(skip_global: bool) -> int:
    pass_count = fail_count = 0

    def assert_true(cond: bool, msg: str):
        nonlocal pass_count, fail_count
        print(f"[{'PASS' if cond else 'FAIL'}] {msg}")
        if cond:
            pass_count += 1
        else:
            fail_count += 1

    repo_files = runtime.core().get_repo_files()
    val_cache = validate_repo._begin_validation_cache(repo_files)
    dot_root = runtime.repo_root() / "dotagents"
    try:
        _run_repo_validations(dot_root, repo_files, val_cache, assert_true)
        _validate_global_wiring(assert_true, skip_global)
    finally:
        validate_repo._end_validation_cache()

    print(f"\nSummary: {pass_count} passed, {fail_count} failed")
    return 0 if fail_count == 0 else 1
