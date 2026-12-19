"""Global home wiring validation for synced modules."""

import os
import re
import stat
import sys

from . import runtime
from .bytesio import _backup_sort_key, _read_checked_text
from .jsonc import _json_equal, _load_validated_json_object, get_json_state
from .links import link_points_to
from .manifests import (
    _is_auto_model,
    load_dotagents_defaults,
    load_dotagents_local_models,
    load_dotagents_mcp,
    load_dotagents_models,
    load_opencode_rule_paths,
)
from .opencode import _managed_oc_prefixes, _merge_claude_settings
from .paths import (
    _path_cmp,
    get_claude_instructions_path,
    get_claude_settings_path,
    get_gemini_instructions_path,
    get_generated_local_mode_path,
    get_generated_local_opencode_config_path,
    get_generated_mode_path,
    get_opencode_config_path,
    resolve_user_path,
    to_slash,
)
from .targets import (
    _build_desired_opencode_config,
    _build_local_opencode_desired,
    _build_local_opencode_mode_text,
    _build_managed_instructions_block,
    _build_opencode_mode_text,
    _iter_gemini_mcp_targets,
    _merge_managed_block,
    _opencode_instruction_scope,
    render_local_dev_shim,
)


def _validate_global_json_file(assert_true, label: str, path):
    return _load_validated_json_object(path, label, assert_true, check_permissions=True)


def _validate_generated_text_file(
    path, label: str, expected_text, match_msg: str, assert_true
):
    assert_true(path.is_file(), f"{label} exists")
    if not path.is_file():
        return
    text = _read_checked_text(path, label, assert_true, require_utf8=True)
    if text is not None and expected_text is not None:
        assert_true(text == expected_text, match_msg)


def _validate_generated_mode(
    home, assert_true, models: dict = None, models_err: str = ""
):
    expected = (
        _build_opencode_mode_text(models)
        if isinstance(models, dict) and not models_err
        else None
    )
    _validate_generated_text_file(
        get_generated_mode_path(home),
        "Generated agent mode",
        expected,
        "Generated agent mode matches resolved models.json",
        assert_true,
    )


def _validate_global_links(home, assert_true, saved_opts: dict):
    dot_root = runtime.repo_root() / "dotagents"
    skills_target = dot_root / ".agents" / "skills"
    ag_link = home / ".agents" / "skills"
    assert_true(
        link_points_to(ag_link, skills_target),
        "~/.agents/skills link points to dotagents/.agents/skills",
    )
    cl_link = home / ".claude" / "skills"
    if saved_opts.get("skip_claude"):
        print(
            "[SKIP] ~/.claude checks skipped (skills, CLAUDE.md, settings.json; skip_claude)"
        )
    else:
        assert_true(
            link_points_to(cl_link, skills_target),
            "~/.claude/skills link points to dotagents/.agents/skills",
        )


def _validate_oc_provider_drift(assert_true, oc: dict, oc_path):
    if "provider" in oc or "providers" in oc:
        return
    bak_candidates = sorted(
        [p for p in oc_path.parent.glob(f"{oc_path.name}.bak*") if p.is_file()],
        key=_backup_sort_key,
        reverse=True,
    )
    if not bak_candidates:
        return
    bst = get_json_state(
        bak_candidates[0], allow_jsonc=oc_path.suffix.lower() == ".jsonc"
    )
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
    home,
    oc: dict,
    desired_instructions: list,
    rule_err: str,
    managed_roots: list,
):
    instr = oc.get("instructions")
    norm_set = (
        {_path_cmp(to_slash(x)) for x in instr} if isinstance(instr, list) else set()
    )
    desired_norm = {_path_cmp(p) for p in desired_instructions}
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
            assert_true(
                resolved_slash in desired_norm,
                f"Global opencode.jsonc managed instruction '{s_i}' is in desired rules",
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
    home,
    assert_true,
    dot_root,
    models: dict = None,
    models_err: str = "",
    mcp: dict = None,
    local_models=None,
    local_err=None,
):
    oc_path = get_opencode_config_path(home)
    shadow_path = oc_path.with_suffix(".json")
    assert_true(
        not shadow_path.is_file(),
        f"Global {shadow_path.name} does not shadow {oc_path.name}",
    )
    oc = _validate_global_json_file(assert_true, "Global opencode.jsonc", oc_path)
    if oc is None:
        return None
    _validate_oc_provider_drift(assert_true, oc, oc_path)

    mode_path = get_generated_mode_path(home)
    rule_paths, _skipped, oc_rule_err = load_opencode_rule_paths(dot_root)
    desired_instructions, managed_roots = _opencode_instruction_scope(
        dot_root, mode_path, [] if oc_rule_err else rule_paths
    )
    if oc_rule_err:
        desired_instructions = []
    _validate_oc_instructions(
        assert_true, home, oc, desired_instructions, oc_rule_err, managed_roots
    )

    defaults, defaults_err = load_dotagents_defaults(dot_root)
    if defaults_err:
        assert_true(
            False,
            f"Could not load opencode.defaults.json for global comparison: {defaults_err}",
        )
        return None

    models_active = isinstance(models, dict) and not models_err
    if local_models is None and local_err is None:
        local_models, local_err = load_dotagents_local_models(dot_root)
    local_active = isinstance(local_models, dict) and not local_err
    expected = _build_desired_opencode_config(
        oc,
        defaults,
        [] if oc_rule_err else rule_paths,
        mode_path,
        dot_root,
        home,
        models=models if models_active else None,
        mcp=mcp,
        local_models=local_models if local_active else None,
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
    if local_active and "provider" in expected:
        assert_true(
            _json_equal(oc.get("provider"), expected.get("provider")),
            "Global opencode.jsonc local 'provider' entries match local-mode-models.template.json",
        )
    return expected


def _validate_gemini_mcp(home, assert_true, mcp: dict = None, mcp_err: str = ""):
    if mcp_err or not isinstance(mcp, dict):
        return
    for label, target_path, gate_dir, merge_fn, match_msg in _iter_gemini_mcp_targets(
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


def _validate_managed_instructions_target(
    target_path,
    label: str,
    dot_root,
    assert_true,
    models: dict = None,
    models_err: str = "",
    require_parent: bool = True,
):
    if require_parent and not (target_path.parent.is_dir() or target_path.is_file()):
        return
    assert_true(target_path.is_file(), f"{label} exists")
    if not target_path.is_file():
        return
    text = _read_checked_text(target_path, label, assert_true, require_utf8=True)
    if text is None:
        return
    if isinstance(models, dict) and not models_err:
        block_text, rule_err = _build_managed_instructions_block(dot_root, models)
        assert_true(
            (not rule_err) and (text == _merge_managed_block(text, block_text)),
            f"{label} managed block matches SSOT",
        )


def _validate_gemini_instructions(
    home,
    dot_root,
    assert_true,
    models: dict = None,
    models_err: str = "",
):
    _validate_managed_instructions_target(
        get_gemini_instructions_path(home),
        "Gemini global instructions",
        dot_root,
        assert_true,
        models=models,
        models_err=models_err,
        require_parent=True,
    )


def _validate_claude_settings(home, assert_true):
    settings_path = get_claude_settings_path(home)
    obj = _validate_global_json_file(assert_true, "Claude settings", settings_path)
    if obj is None:
        return
    try:
        expected = _merge_claude_settings(obj)
    except ValueError as exc:
        assert_true(False, f"Claude settings schema is valid ({exc})")
        return
    actual_deny = (obj.get("permissions") or {}).get("deny")
    expected_deny = expected["permissions"]["deny"]
    assert_true(
        _json_equal(actual_deny, expected_deny),
        "Claude settings 'permissions.deny' includes managed deny rules",
    )


def _validate_local_mode_content(
    home,
    dot_root,
    assert_true,
    local_models: dict,
    mode_path,
    cfg: dict,
    merged_oc: dict = None,
):
    rule_paths, _skipped, rule_err = load_opencode_rule_paths(dot_root)
    assert_true(
        not rule_err,
        runtime.label_with_detail(
            "OpenCode rules resolve cleanly for local mode", rule_err
        ),
    )
    if isinstance(merged_oc, dict):
        base_oc = merged_oc
    else:
        oc_state = get_json_state(get_opencode_config_path(home))
        base_oc = oc_state["obj"] if isinstance(oc_state.get("obj"), dict) else {}
    expected, pr_err = _build_local_opencode_desired(
        base_oc, dot_root, mode_path, local_models, [] if rule_err else rule_paths
    )
    assert_true(
        not pr_err,
        runtime.label_with_detail("Local prompts resolve cleanly", pr_err),
    )
    if pr_err or rule_err or expected is None:
        return
    assert_true(
        _json_equal(cfg, expected),
        "Generated local OpenCode config matches resolved local-mode-models.template.json",
    )


def _validate_local_mode_files(
    home,
    dot_root,
    assert_true,
    merged_oc: dict = None,
    local_models=None,
    local_err=None,
):
    if not (dot_root / ".agents" / "local-mode-models.template.json").is_file():
        return
    if local_models is None and local_err is None:
        local_models, local_err = load_dotagents_local_models(dot_root)
    lm_err = local_err or ""
    assert_true(
        not lm_err,
        runtime.label_with_detail("Local model configuration resolves cleanly", lm_err),
    )
    if lm_err or not isinstance(local_models, dict):
        return
    mode_path = get_generated_local_mode_path(home)
    _validate_generated_text_file(
        mode_path,
        "Generated local agent mode",
        _build_local_opencode_mode_text(local_models),
        "Generated local agent mode matches resolved local-mode-models.template.json",
        assert_true,
    )
    cfg_path = get_generated_local_opencode_config_path(home)
    cfg = _validate_global_json_file(
        assert_true, "Generated local OpenCode config", cfg_path
    )
    if cfg is None:
        return
    try:
        raw = cfg_path.read_bytes()
    except OSError as exc:
        assert_true(False, f"Generated local OpenCode config is readable: {exc}")
    else:
        assert_true(
            b"\r" not in raw, "Generated local OpenCode config uses LF line endings"
        )
    _validate_local_mode_content(
        home, dot_root, assert_true, local_models, mode_path, cfg, merged_oc=merged_oc
    )


def _validate_local_dev_shim(home, assert_true):
    name, desired, executable = render_local_dev_shim(runtime.repo_root())
    shim_path = home / ".local" / "bin" / name
    assert_true(shim_path.is_file(), f"Global local-dev launcher exists: {name}")
    assert_true(
        not shim_path.is_symlink(),
        f"Global local-dev launcher '{name}' is not a symlink",
    )
    if not shim_path.is_file():
        return
    try:
        actual = shim_path.read_bytes()
    except OSError as exc:
        assert_true(False, f"Global local-dev launcher is readable: {exc}")
        return
    assert_true(
        actual == desired,
        f"Global local-dev launcher '{name}' matches current repo path",
    )
    if executable and not runtime.is_windows():
        mode = stat.S_IMODE(os.stat(shim_path).st_mode)
        assert_true(
            (mode & 0o111) != 0,
            f"Global local-dev launcher '{name}' is executable ({mode:04o})",
        )


def validate_global_dotagents(home, assert_true, saved_opts: dict = None):
    saved_opts = saved_opts or {}
    dot_root = runtime.repo_root() / "dotagents"
    models, models_err = load_dotagents_models(dot_root)
    assert_true(
        not models_err,
        runtime.label_with_detail("Model configuration resolves cleanly", models_err),
    )
    mcp, mcp_err = load_dotagents_mcp(dot_root)
    assert_true(
        not mcp_err,
        runtime.label_with_detail("MCP configuration resolves cleanly", mcp_err),
    )
    local_models, local_err = load_dotagents_local_models(dot_root)

    _validate_global_links(home, assert_true, saved_opts)
    _validate_generated_mode(home, assert_true, models=models, models_err=models_err)
    merged_oc = _validate_global_opencode(
        home,
        assert_true,
        dot_root,
        models=models,
        models_err=models_err,
        mcp=mcp,
        local_models=local_models,
        local_err=local_err,
    )
    _validate_local_mode_files(
        home,
        dot_root,
        assert_true,
        merged_oc=merged_oc,
        local_models=local_models,
        local_err=local_err,
    )
    _validate_local_dev_shim(home, assert_true)
    _validate_gemini_instructions(
        home, dot_root, assert_true, models=models, models_err=models_err
    )
    _validate_gemini_mcp(home, assert_true, mcp=mcp, mcp_err=mcp_err)
    if not saved_opts.get("skip_claude"):
        _validate_managed_instructions_target(
            get_claude_instructions_path(home),
            "Claude global instructions",
            dot_root,
            assert_true,
            models=models,
            models_err=models_err,
            require_parent=False,
        )
        _validate_claude_settings(home, assert_true)
