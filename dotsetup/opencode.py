"""OpenCode and Gemini configuration merge helpers."""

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
