"""Frontmatter, rules, table-driven manifest schemas/loaders, and MCP resolution."""

import copy
import math
import os
import re
import urllib.parse

from . import runtime
from .jsonc import strict_json_loads
from .paths import is_subpath, to_slash

_MCP_URL_PLACEHOLDER_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
_MCP_URL_PORT_PLACEHOLDER_RE = re.compile(r":\$\{[A-Za-z_][A-Za-z0-9_]*\}")
_LOCAL_PROMPT_ROLES = ("orchestrator", "coder", "reviewer")
_LOCAL_SLOTS = ("orchestrator", "worker", "review", "title")
_LOCAL_ALLOWED_MODEL_PREFIXES = ("basalt/", "strata/", "ollama/")
_LOCAL_VALID_ENGINES = frozenset({"basalt", "strata", "ollama"})


def parse_frontmatter(text: str):
    m = runtime.FRONTMATTER_RE.match(text)
    return m.group(1) if m else None


def get_frontmatter_value(fm: str, key: str):
    m = re.search(rf"(?m)^{re.escape(key)}:[ \t]*(.*)$", fm)
    if not m:
        return None
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val


def load_dotagents_rule_files(dot_root):
    rules_root = dot_root / ".agents" / "rules"
    if not rules_root.is_dir():
        return [], f"Missing rule directory: {to_slash(rules_root)}"
    files = sorted((p for p in rules_root.rglob("*.md") if p.is_file()), key=to_slash)
    if not files:
        return [], f"No rule files under {to_slash(rules_root)}"
    return files, ""


def _read_always_on_rules(dot_root):
    """Return ([(rel_label, body, path_slash), ...], skipped_paths, error)."""
    cache = runtime.validation_cache()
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


def _scan_always_on_rules(dot_root):
    files, err = load_dotagents_rule_files(dot_root)
    if err:
        return [], [], err
    rules, skipped = [], []
    agents_root = dot_root / ".agents"
    for rfile in files:
        try:
            rtext = runtime.core().read_utf8(rfile)
        except (OSError, UnicodeDecodeError) as exc:
            return [], [], f"Cannot read {to_slash(rfile)}: {exc}"
        fm = parse_frontmatter(rtext)
        if fm is None:
            return [], [], f"Missing YAML frontmatter in {to_slash(rfile)}"
        trigger = get_frontmatter_value(fm, "trigger")
        if trigger not in runtime.VALID_TRIGGERS:
            return [], [], f"Invalid trigger '{trigger}' in {to_slash(rfile)}"
        if trigger == "always_on":
            body = runtime.FRONTMATTER_RE.sub(
                "", rtext.replace("\r\n", "\n"), count=1
            ).strip()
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


def load_opencode_rule_paths(dot_root):
    """Return (always_on_paths, skipped_paths, error)."""
    rules, skipped, err = _read_always_on_rules(dot_root)
    return [path_slash for (_rel, _body, path_slash) in rules], skipped, err


def _is_auto_model(value) -> bool:
    return (
        value is None
        or str(value).strip() == ""
        or str(value).strip().lower() == "auto"
    )


# ---------------------------------------------------------------------------
# Lightweight table-driven schema validator
# ---------------------------------------------------------------------------


def _is_strict_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_num(value) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and (isinstance(value, int) or math.isfinite(value))
    )


def _check_scalar(val, spec, path: str) -> str:
    if spec == "str":
        if not isinstance(val, str) or not val.strip():
            return f"{path} must be a non-empty string"
    elif spec == "bool":
        if not isinstance(val, bool):
            return f"{path} must be a boolean"
    elif spec == "pos_int":
        if not (_is_strict_int(val) and val > 0):
            return f"{path} must be a positive integer"
    elif spec == "nonneg_num":
        if not (_is_finite_num(val) and val >= 0):
            return f"{path} must be a non-negative number"
    elif isinstance(spec, tuple):
        kind = spec[0]
        if kind == "int_ge":
            if not (_is_strict_int(val) and val >= spec[1]):
                return f"{path} must be an integer >= {spec[1]}"
        elif kind == "num_range":
            lo, hi, open_lo = spec[1], spec[2], spec[3]
            ok = _is_finite_num(val) and (val > lo if open_lo else val >= lo) and val <= hi
            if not ok:
                bracket = "(" if open_lo else "["
                return f"{path} must be a number in {bracket}{lo}, {hi}]"
        elif kind == "enum":
            if not isinstance(val, str) or val not in spec[1]:
                return f"{path} must be one of {sorted(spec[1])}"
    return ""


def _check_str_list(val, path: str, *, unique: bool = False, kind: str = "") -> list:
    if not isinstance(val, list):
        return [f"{path} must be a list"]
    errs = []
    if unique:
        if any(not isinstance(s, str) or not s.strip() for s in val):
            return [f"{path} must be a list of non-empty strings"]
        if len(set(val)) != len(val):
            return [f"{path} must not contain duplicates"]
        return errs
    for idx, item in enumerate(val):
        if not isinstance(item, str) or not item.strip():
            errs.append(f"{path[:-1]}[{idx}]' must be a non-empty string")
            continue
        if kind == "regex":
            try:
                re.compile(item)
            except re.error as exc:
                errs.append(
                    f"{path[:-1]}[{idx}]' is not a valid regex ({item}): {exc}"
                )
        elif kind == "env_var" and not runtime.MCP_ENV_VAR_RE.match(item):
            errs.append(f"{path[:-1]}[{idx}]' must be an environment variable name")
    return errs


def _check_str_map(val, path: str) -> list:
    if not isinstance(val, dict):
        return [f"{path} must be an object"]
    errs = []
    for k, v in val.items():
        if not isinstance(k, str) or not k.strip():
            errs.append(f"{path} has an empty key")
        elif not isinstance(v, str) or not v.strip():
            errs.append(f"{path}.{k} must be a non-empty string")
    return errs


def _check_object_schema(
    obj,
    schema: dict,
    label: str,
    prefix: str = "",
    *,
    skip_none: bool = False,
    unknown_word: str = "key(s)",
) -> list:
    if not isinstance(obj, dict):
        target = f"{label} '{prefix}'" if prefix else label
        return [f"{target} must be an object"]
    errs = []
    unknown = set(obj) - set(schema)
    if unknown:
        target = f"{label} '{prefix}'" if prefix else label
        errs.append(f"{target} has unknown {unknown_word}: {', '.join(sorted(unknown))}")
    for key, spec in schema.items():
        if key not in obj or (skip_none and obj[key] is None):
            continue
        fpath = f"{prefix}.{key}" if prefix else key
        path = f"{label} '{fpath}'"
        val = obj[key]
        if isinstance(spec, dict):
            errs.extend(_check_object_schema(val, spec, label, fpath))
        elif spec == "loopback_url":
            _validate_loopback_url(val, label, key, errs)
        elif spec == "unique_str_list":
            errs.extend(_check_str_list(val, path, unique=True))
        else:
            msg = _check_scalar(val, spec, path)
            if msg:
                errs.append(msg)
    return errs


def _compile_forbidden_patterns(forb) -> list:
    compiled = []
    if isinstance(forb, list):
        for item in forb:
            if isinstance(item, str) and item.strip():
                try:
                    compiled.append(re.compile(item))
                except re.error:
                    pass
    return compiled


# ---------------------------------------------------------------------------
# Default models.json manifest
# ---------------------------------------------------------------------------


def _validate_models_schema(obj, label: str) -> list:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    errs = []
    allowed = {"mode_policy", "worker", "review", "title", "fallbacks", "forbidden"}
    unknown = set(obj) - allowed
    if unknown:
        errs.append(f"{label} has unknown key(s): {', '.join(sorted(unknown))}")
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
        val = obj[slot]
        if not isinstance(val, dict):
            errs.append(f"{label} '{slot}' must be an object")
            continue
        unk = set(val) - {"provider", "model", "variant"}
        if unk:
            errs.append(f"{label} '{slot}' has unknown field(s): {', '.join(sorted(unk))}")
        for field in ("provider", "model", "variant"):
            if field in val and val[field] is not None and not isinstance(val[field], str):
                errs.append(f"{label} '{slot}.{field}' must be a string or null")
    for key, kind in (("fallbacks", ""), ("forbidden", "regex")):
        if key not in obj:
            errs.append(f"{label} missing '{key}'")
        else:
            errs.extend(_check_str_list(obj[key], f"{label} '{key}'", kind=kind))
    compiled = _compile_forbidden_patterns(obj.get("forbidden"))
    if compiled:
        for slot in ("worker", "review", "title"):
            val = obj.get(slot)
            model = val.get("model") if isinstance(val, dict) else None
            if isinstance(model, str) and any(rx.search(model) for rx in compiled):
                errs.append(f"{label} '{slot}.model' matches a forbidden pattern: {model}")
        if isinstance(obj.get("fallbacks"), list):
            for idx, item in enumerate(obj["fallbacks"]):
                if isinstance(item, str) and any(rx.search(item) for rx in compiled):
                    errs.append(
                        f"{label} 'fallbacks[{idx}]' matches a forbidden pattern: {item}"
                    )
    return errs


# ---------------------------------------------------------------------------
# Local-mode models manifest (table-driven)
# ---------------------------------------------------------------------------

_LOCAL_SLOT_SCHEMA = {
    "provider": "str",
    "model": "str",
    "base_model": "str",
    "fallback_base_model": "str",
    "num_ctx": "pos_int",
    "num_predict": "pos_int",
    "temperature": "nonneg_num",
    "top_p": ("num_range", 0, 1, True),
    "top_k": ("int_ge", -1),
    "min_p": ("num_range", 0, 1, False),
    "reasoning_effort": ("enum", frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})),
}

_LOCAL_RUNTIME_SCHEMA = {
    "engine": ("enum", _LOCAL_VALID_ENGINES),
    "api_host": "loopback_url",
    "ollama_host": "loopback_url",
    "strata_profile": "str",
    "ple_io": ("enum", frozenset({"direct", "ram"})),
    "drafter": "str",
    "max_loaded_models": "pos_int",
    "num_parallel": "pos_int",
    "flash_attention": "bool",
    "kv_cache_type": "str",
    "keep_alive": "str",
    "idle_unload_sec": ("int_ge", 0),
    "vision": ("enum", frozenset({"off", "dynamic", "cpu"})),
    "mcp_servers": "unique_str_list",
    "min_free_vram_mib": "pos_int",
    "min_free_ram_mib": "pos_int",
    "min_steady_free_ram_mib": "pos_int",
    "max_vram_mib": "pos_int",
    "compaction": {
        "auto": "bool",
        "background": "bool",
        "buffer": "str",
        "keep": {"tokens": "pos_int"},
    },
    "basalt": {
        "vram_reserve_mib": ("int_ge", 0),
        "ram_reserve_mib": ("int_ge", 0),
        "checkpoint_pool_mib": ("int_ge", 0),
        "prompt_cache": ("int_ge", 1),
        "ple_row_cache": ("int_ge", 1),
        "prefill_cpu_share": ("num_range", 0.0, 1.0, False),
        "adapt_every": ("int_ge", 1),
        "max_running": ("int_ge", 1),
        "thinking_temperature": ("num_range", 0.0, 2.0, False),
        "thinking_max_codeblocks": ("int_ge", 1),
        "thinking_loop_tokens": ("int_ge", 1),
        "force_call_on_reopen": "bool",
        "fit_max_tokens": "bool",
        "totals_file": "str",
    },
    "tool_output": {"max_lines": "pos_int", "max_bytes": "pos_int"},
    "steps": {"orchestrator": "pos_int", "worker": "pos_int", "review": "pos_int"},
}


def _validate_loopback_url(url_val, label: str, key: str, errs: list):
    if not isinstance(url_val, str) or not url_val.strip():
        errs.append(f"{label} 'runtime.{key}' must be a non-empty string")
        return
    valid = not any(ch.isspace() for ch in url_val) and ";" not in url_val
    try:
        parsed = urllib.parse.urlparse(url_val)
        port = parsed.port
        if valid and (
            parsed.scheme not in ("http", "https")
            or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
            or parsed.params
            or parsed.netloc.endswith(":")
            or (port is not None and not (1 <= port <= 65535))
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/")
            or "?" in url_val
            or "#" in url_val
        ):
            valid = False
    except ValueError:
        valid = False
    if not valid:
        errs.append(f"{label} 'runtime.{key}' must be an http(s) loopback URL")


def _validate_local_slot(val, label: str, slot: str) -> list:
    errs = _check_object_schema(
        val, _LOCAL_SLOT_SCHEMA, label, slot, skip_none=True, unknown_word="field(s)"
    )
    if not isinstance(val, dict):
        return errs
    model = val.get("model")
    if not isinstance(model, str) or not model.strip():
        if "model" not in val or val["model"] is None:
            errs.append(f"{label} '{slot}.model' must be a non-empty string")
    elif not model.startswith(_LOCAL_ALLOWED_MODEL_PREFIXES):
        errs.append(f"{label} '{slot}.model' must use a local provider prefix")
    elif not model.split("/", 1)[1].strip():
        errs.append(f"{label} '{slot}.model' must include a non-empty model alias")
    elif isinstance(val.get("provider"), str) and val["provider"].strip():
        if not model.startswith(f"{val['provider'].strip()}/"):
            errs.append(
                f"{label} '{slot}.model' must match provider '{val['provider']}'"
            )
    if (
        "base_model" not in val
        or val["base_model"] is None
    ):
        errs.append(f"{label} '{slot}.base_model' must be a non-empty string")
    return errs


def _validate_local_engine_matches(obj: dict, label: str) -> list:
    rt = obj.get("runtime")
    if not isinstance(rt, dict):
        return []
    engine = "ollama" if "engine" not in rt else rt.get("engine")
    if not isinstance(engine, str) or engine not in _LOCAL_VALID_ENGINES:
        return []
    errs = []
    for slot in _LOCAL_SLOTS:
        val = obj.get(slot)
        if not isinstance(val, dict):
            continue
        provider = val.get("provider")
        if isinstance(provider, str) and provider.strip() and provider.strip() != engine:
            errs.append(f"{label} '{slot}.provider' must match runtime.engine '{engine}'")
        model = val.get("model")
        if isinstance(model, str) and "/" in model:
            prefix = model.split("/", 1)[0]
            if prefix != engine:
                errs.append(
                    f"{label} '{slot}.model' provider '{prefix}' must match runtime.engine '{engine}'"
                )
    return errs


def _validate_local_models_schema(obj, label: str) -> list:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    errs = []
    allowed = {"mode_policy", *_LOCAL_SLOTS, "runtime", "forbidden"}
    unknown = set(obj) - allowed
    if unknown:
        errs.append(f"{label} has unknown key(s): {', '.join(sorted(unknown))}")
    if "mode_policy" in obj and (
        not isinstance(obj["mode_policy"], str) or not obj["mode_policy"].strip()
    ):
        errs.append(f"{label} 'mode_policy' must be a non-empty string")
    for slot in _LOCAL_SLOTS:
        if slot not in obj:
            errs.append(f"{label} missing '{slot}'")
        else:
            errs.extend(_validate_local_slot(obj[slot], label, slot))
    if "runtime" not in obj:
        errs.append(f"{label} missing 'runtime'")
    else:
        errs.extend(_check_object_schema(obj["runtime"], _LOCAL_RUNTIME_SCHEMA, label, "runtime"))
    errs.extend(_validate_local_engine_matches(obj, label))
    errs.extend(_check_str_list(obj.get("forbidden"), f"{label} 'forbidden'", kind="regex"))
    compiled = _compile_forbidden_patterns(obj.get("forbidden"))
    for slot in _LOCAL_SLOTS:
        slot_obj = obj.get(slot)
        if not isinstance(slot_obj, dict):
            continue
        for field in ("model", "base_model", "fallback_base_model"):
            value = slot_obj.get(field)
            if isinstance(value, str) and any(rx.search(value) for rx in compiled):
                errs.append(f"{label} '{slot}.{field}' matches a forbidden pattern: {value}")
    return errs


# ---------------------------------------------------------------------------
# MCP manifest & runtime resolution
# ---------------------------------------------------------------------------


def _is_valid_remote_mcp_url(url) -> bool:
    if not isinstance(url, str) or not url or any(ch.isspace() for ch in url):
        return False
    probe = _MCP_URL_PORT_PLACEHOLDER_RE.sub(":8080", url)
    probe = _MCP_URL_PLACEHOLDER_RE.sub("placeholder", probe)
    if "${" in probe:
        return False
    try:
        parsed = urllib.parse.urlparse(probe)
        scheme_probe = _MCP_URL_PLACEHOLDER_RE.sub(
            "placeholder", _MCP_URL_PORT_PLACEHOLDER_RE.sub("", url)
        )
        if (
            _MCP_URL_PLACEHOLDER_RE.match(url)
            and "://" not in url
            and not urllib.parse.urlparse(scheme_probe).scheme
        ):
            parsed = urllib.parse.urlparse("https://" + probe)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.netloc.endswith(":")
            or not parsed.hostname
        ):
            return False
        if parsed.port is not None and not (1 <= parsed.port <= 65535):
            return False
    except ValueError:
        return False
    return True


def _validate_mcp_entry(name, spec, label: str) -> list:
    sp = f"{label} '{name}'"
    if not isinstance(name, str) or not name.strip():
        return [f"{label} has an empty server name"]
    if not isinstance(spec, dict):
        return [f"{sp} must be a JSON object"]
    errs = []
    unknown = set(spec) - {"enabled", "requires_env", "command", "args", "env", "url", "headers"}
    if unknown:
        errs.append(f"{sp} has unknown key(s): {', '.join(sorted(unknown))}")
    if "enabled" in spec and not isinstance(spec["enabled"], bool):
        errs.append(f"{sp} 'enabled' must be a boolean")
    if "requires_env" in spec:
        errs.extend(_check_str_list(spec["requires_env"], f"{sp} 'requires_env'", kind="env_var"))
    has_cmd, has_url = "command" in spec, "url" in spec
    if has_cmd == has_url:
        errs.append(f"{sp} must define exactly one of 'command' or 'url'")
    elif has_cmd:
        if not isinstance(spec.get("command"), str) or not spec["command"].strip():
            errs.append(f"{sp} 'command' must be a non-empty string")
        if "headers" in spec:
            errs.append(f"{sp} stdio server must not define 'headers'")
        if "args" in spec and (
            not isinstance(spec["args"], list) or any(not isinstance(a, str) for a in spec["args"])
        ):
            errs.append(f"{sp} 'args' must be a list of strings")
        if "env" in spec:
            errs.extend(_check_str_map(spec["env"], f"{sp} 'env'"))
    else:
        url = spec.get("url")
        if not isinstance(url, str) or not url.strip():
            errs.append(f"{sp} 'url' must be a non-empty string")
        elif not _is_valid_remote_mcp_url(url):
            errs.append(f"{sp} 'url' must be an http(s) URL")
        for banned in ("args", "env"):
            if banned in spec:
                errs.append(f"{sp} remote server must not define '{banned}'")
        if "headers" in spec:
            errs.extend(_check_str_map(spec["headers"], f"{sp} 'headers'"))
    return errs


def _validate_mcp_schema(obj, label: str) -> list:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    errs = []
    for name, spec in obj.items():
        errs.extend(_validate_mcp_entry(name, spec, label))
    return errs


# ---------------------------------------------------------------------------
# Cached manifest loaders & MCP resolution helpers
# ---------------------------------------------------------------------------


def _load_cached_manifest(
    path, cache_bucket: str, missing_msg: str, invalid_prefix: str, validate_fn
):
    cache = runtime.validation_cache()
    cache_key = str(path)
    if cache is not None:
        hit = cache.setdefault(cache_bucket, {}).get(cache_key)
        if hit is not None:
            obj, err = hit
            return (copy.deepcopy(obj), err) if obj is not None else (None, err)
    if not path.is_file():
        result = (None, missing_msg)
    else:
        try:
            obj = strict_json_loads(runtime.core().read_utf8(path))
        except Exception as exc:
            result = (None, f"{invalid_prefix}: {exc}")
        else:
            errs = validate_fn(obj)
            result = (None, "; ".join(errs)) if errs else (obj, "")
    if cache is not None:
        cache.setdefault(cache_bucket, {})[cache_key] = result
    obj, err = result
    return (copy.deepcopy(obj), err) if obj is not None else (None, err)


def load_dotagents_models(dot_root):
    base_path = dot_root / ".agents" / "models.json"
    return _load_cached_manifest(
        base_path,
        "models",
        f"Missing models manifest: {to_slash(base_path)}",
        f"Invalid JSON in {to_slash(base_path)}",
        lambda obj: _validate_models_schema(obj, "dotagents/.agents/models.json"),
    )


def load_dotagents_local_models(dot_root):
    base_path = dot_root / ".agents" / "local-mode-models.template.json"
    return _load_cached_manifest(
        base_path,
        "local_models",
        f"Missing local models manifest: {to_slash(base_path)}",
        f"Invalid JSON in {to_slash(base_path)}",
        lambda obj: _validate_local_models_schema(
            obj, "dotagents/.agents/local-mode-models.template.json"
        ),
    )


def load_dotagents_local_prompts(dot_root):
    prompts_dir = dot_root / ".agents" / "local"
    out = {}
    for role in _LOCAL_PROMPT_ROLES:
        p = prompts_dir / f"{role}.md"
        if not p.is_file():
            return None, f"Missing local prompt: {to_slash(p)}"
        try:
            text = runtime.core().read_utf8(p).strip()
        except (OSError, UnicodeDecodeError) as exc:
            return None, f"Cannot read {to_slash(p)}: {exc}"
        if not text:
            return None, f"Empty local prompt: {to_slash(p)}"
        out[role] = text
    return out, ""


def load_dotagents_mcp(dot_root):
    path = dot_root / ".agents" / "mcp.json"
    return _load_cached_manifest(
        path,
        "mcp",
        f"Missing MCP manifest: {to_slash(path)}",
        f"Invalid JSON in {to_slash(path)}",
        lambda obj: _validate_mcp_schema(obj, "dotagents/.agents/mcp.json"),
    )


def load_dotagents_defaults(dot_root):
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
    if not runtime.is_windows():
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
    cache = runtime.validation_cache()
    if cache is None:
        return runtime.core()._read_windows_user_env()
    if cache["win_env"] is runtime.UNSET:
        cache["win_env"] = runtime.core()._read_windows_user_env()
    return cache["win_env"]


def _resolve_active_mcp_servers(mcp_obj: dict, environ: dict = None) -> tuple:
    if environ is None:
        win_env = _cached_windows_user_env()
        win_env_upper = {str(k).upper(): v for k, v in (win_env or {}).items()}
        lookup = lambda var: (
            os.environ.get(var, "")
            if var in os.environ
            else win_env_upper.get(var.upper(), "")
        )
    else:
        lookup = lambda var: environ.get(var, "")
    active, managed = {}, []
    for name, spec in (mcp_obj or {}).items():
        managed.append(name)
        if not isinstance(spec, dict) or spec.get("enabled") is False:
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
    if runtime.is_windows() and cmd.lower() in ("npx", "npm", "pnpm"):
        return ("cmd.exe", ["/d", "/c", cmd] + resolved_args)
    return (cmd, resolved_args)


def _to_opencode_env_syntax(val: str) -> str:
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", r"{env:\1}", val)
