"""OpenCode, Gemini, and Claude configuration merge helpers."""

import copy
import os

from .manifests import _is_auto_model, _resolve_active_mcp_servers
from .manifests import _resolve_stdio_command, _to_opencode_env_syntax
from .paths import _path_cmp, resolve_user_path, to_slash


def _managed_oc_prefixes(managed_roots: list) -> list:
    prefixes = []
    for root in managed_roots:
        for raw in (to_slash(root), to_slash(os.path.realpath(str(root)))):
            prefix = _path_cmp(raw.rstrip("/")) + "/"
            if prefix not in prefixes:
                prefixes.append(prefix)
    return prefixes


def _merge_oc_instructions(
    oc_desired: dict, desired_instructions: list, managed_roots: list, home=None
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
    home=None,
    models: dict = None,
    mcp: dict = None,
    local_models: dict = None,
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
    if isinstance(local_models, dict):
        base_providers = (
            oc_desired.get("provider")
            if isinstance(oc_desired.get("provider"), dict)
            else {}
        )
        local_providers = _ensure_local_providers(base_providers, local_models)
        if local_providers:
            merged_providers = copy.deepcopy(base_providers)
            merged_providers.update(local_providers)
            oc_desired["provider"] = merged_providers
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


_CLAUDE_SECRET_PATTERNS = (
    ".secrets/**",
    "**/.secrets/**",
    ".env",
    "**/.env",
    ".env.local",
    "**/.env.local",
    ".env.*.local",
    "**/.env.*.local",
    "**/*.pem",
    "**/*.key",
    "**/id_rsa",
    "**/id_ed25519",
)
CLAUDE_MANAGED_DENY_RULES = tuple(
    f"{tool}({pat})" for tool in ("Read", "Edit") for pat in _CLAUDE_SECRET_PATTERNS
)


def _merge_claude_settings(base: dict) -> dict:
    if not isinstance(base, dict):
        raise ValueError("Claude settings must be a JSON object")
    merged = copy.deepcopy(base)
    if "permissions" not in merged:
        permissions = {}
    elif isinstance(merged["permissions"], dict):
        permissions = copy.deepcopy(merged["permissions"])
    else:
        raise ValueError("Claude settings 'permissions' must be an object")
    if "deny" not in permissions:
        deny = []
    elif isinstance(permissions["deny"], list):
        deny = copy.deepcopy(permissions["deny"])
    else:
        raise ValueError("Claude settings 'permissions.deny' must be an array")
    for rule in CLAUDE_MANAGED_DENY_RULES:
        if rule not in deny:
            deny.append(rule)
    permissions["deny"] = deny
    merged["permissions"] = permissions
    return merged


_LOCAL_ALLOWED_PROVIDERS = ("basalt", "strata", "ollama")
_LOCAL_PROVIDER_DISPLAY = {
    "basalt": "Basalt Local (Blackwell)",
    "strata": "Strata Local",
    "ollama": "Ollama Local",
}
_LOCAL_COMMANDS = {
    "local-loop": {
        "description": "Run 100% local autonomous improvement loop until ZERO_REMAINING_ISSUES",
        "template": (
            "`local-autonomous-dev` スキルとオーケストレーター規約に従い、以下の課題に対して"
            "計画→`local-coder`実装・単一検証(対象リポジトリの`AGENTS.md`またはマニフェストに応じた検証コマンド)→`local-reviewer`段階的9軸監査(変更＋影響範囲の高速収束→文脈排除の全体最終ゲート)→修正の自律ループを実行し、"
            "`ZERO_REMAINING_ISSUES` 収束まで完走せよ（最大5ラウンド・2回連続同一失敗時は停止）。課題: $ARGUMENTS"
        ),
    },
    "local-audit": {
        "description": "Run 100% local read-only context-free full-repo 9-axis adversarial audit",
        "template": (
            "`local-reviewer` サブエージェントのみを用いて、実装意図や範囲限定の文脈を排除した"
            "リポジトリ全体に対する読み取り専用 9 軸敵対的監査を実行し、根拠付き欠陥一覧または `ZERO_REMAINING_ISSUES` を報告せよ。対象リポジトリ: $ARGUMENTS"
        ),
    },
}


def _strip_provider_prefix(model_id: str) -> str:
    return model_id.split("/", 1)[1] if "/" in model_id else model_id


def _ensure_local_provider(
    providers: dict, base_providers: dict, pname: str, api_host: str, ollama_host: str
) -> dict:
    if pname in providers:
        return providers[pname]["models"]
    existing = base_providers.get(pname)
    prov = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    prov.setdefault("npm", "@ai-sdk/openai-compatible")
    prov.setdefault("name", _LOCAL_PROVIDER_DISPLAY.get(pname, pname))
    opts = prov.get("options") if isinstance(prov.get("options"), dict) else {}
    host = ollama_host if pname == "ollama" else api_host
    opts["baseURL"] = f"{host}/v1"
    if pname in ("basalt", "strata") and not opts.get("apiKey"):
        opts["apiKey"] = "local"
    prov["options"] = opts
    prov["models"] = prov.get("models") if isinstance(prov.get("models"), dict) else {}
    providers[pname] = prov
    return prov["models"]


def _local_slot_label(cfg: dict) -> str:
    effort = str(cfg.get("reasoning_effort") or "").strip().lower()
    if effort == "none":
        return "Qwen4 (No Thinking)"
    return "Qwen4 (Thinking)"


def _configure_local_model_entry(
    entry: dict, cfg: dict, pname: str, label: str, *, merge_limits: bool = False
):
    entry["name"] = label
    entry["tool_call"] = True
    if pname != "ollama" and cfg.get("base_model"):
        entry["id"] = str(cfg["base_model"])
        compat = (
            copy.deepcopy(entry.get("compatibility"))
            if isinstance(entry.get("compatibility"), dict)
            else {}
        )
        compat["reasoningField"] = "reasoning_content"
        entry["compatibility"] = compat
    mopts = (
        copy.deepcopy(entry.get("options"))
        if isinstance(entry.get("options"), dict)
        else {}
    )
    for src, dst, is_set in (
        ("reasoning_effort", "reasoningEffort", bool),
        ("temperature", "temperature", lambda v: v is not None),
        ("top_p", "topP", lambda v: v is not None),
    ):
        val = cfg.get(src)
        if is_set(val):
            mopts[dst] = val
        elif not merge_limits:
            mopts.pop(dst, None)
    if mopts:
        entry["options"] = mopts
    elif not merge_limits:
        entry.pop("options", None)
    limit = (
        copy.deepcopy(entry.get("limit"))
        if isinstance(entry.get("limit"), dict)
        else {}
    )
    for src, dst in (("num_ctx", "context"), ("num_predict", "output")):
        if cfg.get(src):
            val = int(cfg[src])
            prev = limit.get(dst)
            limit[dst] = (
                max(prev, val)
                if merge_limits and isinstance(prev, int) and not isinstance(prev, bool)
                else val
            )
        elif not merge_limits:
            limit.pop(dst, None)
    if limit:
        entry["limit"] = limit
    elif not merge_limits:
        entry.pop("limit", None)


def _ensure_local_providers(base_providers: dict, local_models: dict) -> dict:
    rt = local_models.get("runtime") or {}
    api_host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    ollama_host = str(rt.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/")
    providers = {}
    seen_aliases = set()
    for slot in ("orchestrator", "worker", "review", "title"):
        cfg = local_models.get(slot) or {}
        model_id = str(cfg.get("model") or "")
        if "/" not in model_id:
            continue
        pname, alias = model_id.split("/", 1)
        if pname not in _LOCAL_ALLOWED_PROVIDERS or not alias:
            continue
        models_map = _ensure_local_provider(
            providers, base_providers, pname, api_host, ollama_host
        )
        entry = (
            copy.deepcopy(models_map.get(alias))
            if isinstance(models_map.get(alias), dict)
            else {}
        )
        shared = (pname, alias) in seen_aliases
        seen_aliases.add((pname, alias))
        _configure_local_model_entry(
            entry, cfg, pname, _local_slot_label(cfg), merge_limits=shared
        )
        models_map[alias] = entry
    return providers


def _agent_runtime_overrides(slot_cfg: dict) -> dict:
    extra = {}
    if isinstance(slot_cfg, dict):
        if slot_cfg.get("temperature") is not None:
            extra["temperature"] = slot_cfg["temperature"]
        if slot_cfg.get("top_p") is not None:
            extra["top_p"] = slot_cfg["top_p"]
        if slot_cfg.get("reasoning_effort"):
            extra["options"] = {"reasoningEffort": slot_cfg["reasoning_effort"]}
    return extra


def _build_local_agents(local_models: dict, prompts: dict) -> dict:
    orch_cfg = local_models.get("orchestrator") or {}
    work_cfg = local_models.get("worker") or {}
    rev_cfg = local_models.get("review") or {}
    title_cfg = local_models.get("title") or {}
    root_model = str(orch_cfg.get("model") or "")
    coder_model = str(work_cfg.get("model") or "")
    review_model = str(rev_cfg.get("model") or coder_model)
    title_model = str(title_cfg.get("model") or root_model)
    steps = (local_models.get("runtime") or {}).get("steps") or {}
    return {
        "title": {
            "model": title_model,
            **_agent_runtime_overrides(title_cfg or orch_cfg),
        },
        "compaction": {"model": root_model, **_agent_runtime_overrides(orch_cfg)},
        "summary": {"model": root_model, **_agent_runtime_overrides(orch_cfg)},
        "local-orchestrator": {
            "description": "100% local root orchestrator for Japanese communication and autonomous loops",
            "mode": "primary",
            "model": root_model,
            "steps": int(steps.get("orchestrator", 40)),
            "system": prompts["orchestrator"],
            **_agent_runtime_overrides(orch_cfg),
            "permissions": [
                {"action": "subagent", "resource": "*", "effect": "deny"},
                {"action": "subagent", "resource": "local-coder", "effect": "allow"},
                {"action": "subagent", "resource": "local-reviewer", "effect": "allow"},
            ],
        },
        "local-coder": {
            "description": "100% local SOTA coding subagent for contract-first multi-file edits and tests",
            "mode": "subagent",
            "model": coder_model,
            "steps": int(steps.get("worker", 30)),
            "system": prompts["coder"],
            **_agent_runtime_overrides(work_cfg),
            "permissions": [{"action": "subagent", "resource": "*", "effect": "deny"}],
        },
        "local-reviewer": {
            "description": "100% local SOTA read-only context-free staged and full-repo adversarial reviewer",
            "mode": "subagent",
            "model": review_model,
            "steps": int(steps.get("review", 12)),
            "system": prompts["reviewer"],
            **_agent_runtime_overrides(rev_cfg or work_cfg),
            "permissions": [
                {"action": "edit", "resource": "*", "effect": "deny"},
                {"action": "subagent", "resource": "*", "effect": "deny"},
            ],
        },
    }


def _build_local_opencode_config(
    base_oc: dict,
    local_models: dict,
    prompts: dict,
    desired_instructions: list,
) -> dict:
    root_model = str((local_models.get("orchestrator") or {}).get("model") or "")
    title_model = str((local_models.get("title") or {}).get("model") or root_model)
    rt = local_models.get("runtime") or {}
    base_providers = (
        base_oc.get("provider") if isinstance(base_oc.get("provider"), dict) else {}
    )
    providers = _ensure_local_providers(base_providers, local_models)
    compaction = copy.deepcopy(
        rt.get("compaction")
        or {
            "auto": True,
            "background": False,
            "buffer": "15%",
            "keep": {"tokens": 12288},
        }
    )
    out = {
        "$schema": "https://opencode.ai/config.json",
        "autoupdate": False,
        "enabled_providers": list(providers.keys()),
        "permissions": [{"action": "websearch", "resource": "*", "effect": "deny"}],
        "default_agent": "local-orchestrator",
        "model": root_model,
        "small_model": title_model,
        "formatter": True,
        "compaction": compaction,
        "tool_output": copy.deepcopy(
            rt.get("tool_output") or {"max_lines": 250, "max_bytes": 16384}
        ),
        "instructions": list(desired_instructions),
        "provider": providers,
        "agents": _build_local_agents(local_models, prompts),
        "commands": copy.deepcopy(_LOCAL_COMMANDS),
    }
    if isinstance(base_oc.get("shell"), str) and base_oc["shell"].strip():
        out["shell"] = base_oc["shell"]
    base_mcp = base_oc.get("mcp")
    if isinstance(base_mcp, dict) and base_mcp:
        out["mcp"] = _local_mcp_entries(base_mcp, rt.get("mcp_servers"))
    return out


def _local_mcp_entries(base_mcp: dict, enabled_names) -> dict:
    entries = _disabled_mcp_entries(base_mcp)
    names = enabled_names if isinstance(enabled_names, list) else []
    for name in names:
        if isinstance(name, str) and name in entries:
            entries[name]["enabled"] = True
    return entries


def _disabled_mcp_entries(base_mcp: dict) -> dict:
    """Build v2-compatible disabled MCP entries (type is required by OpenCode v2)."""
    disabled = {}
    for name, spec in base_mcp.items():
        entry = copy.deepcopy(spec) if isinstance(spec, dict) else {}
        entry["enabled"] = False
        if not entry.get("type"):
            entry["type"] = "remote" if entry.get("url") else "local"
        if entry["type"] == "local" and not entry.get("command"):
            entry["command"] = ["true"]
        disabled[name] = entry
    return disabled
