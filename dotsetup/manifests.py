"""Frontmatter, rules, manifest schemas/loaders, and MCP resolution."""

import copy
import math
import os
import re
import urllib.parse

from . import runtime
from .jsonc import strict_json_loads
from .paths import is_subpath, to_slash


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


def _validate_models_slots(obj: dict, label: str) -> list:
    errs = []
    for slot in ("worker", "review", "title"):
        if slot not in obj:
            errs.append(f"{label} missing '{slot}'")
            continue
        val = obj.get(slot)
        if not isinstance(val, dict):
            errs.append(f"{label} '{slot}' must be an object")
            continue
        unknown_fields = set(val) - {"provider", "model", "variant"}
        if unknown_fields:
            errs.append(
                f"{label} '{slot}' has unknown field(s): {', '.join(sorted(unknown_fields))}"
            )
        for field in ("provider", "model", "variant"):
            if (
                field in val
                and val[field] is not None
                and not isinstance(val[field], str)
            ):
                errs.append(f"{label} '{slot}.{field}' must be a string or null")
    return errs


def _validate_models_lists(obj: dict, label: str) -> list:
    errs = []
    for list_key in ("fallbacks", "forbidden"):
        if list_key not in obj:
            errs.append(f"{label} missing '{list_key}'")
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


def _validate_models_forbidden(obj: dict, label: str) -> list:
    errs = []
    compiled = []
    forb = obj.get("forbidden")
    if isinstance(forb, list):
        for item in forb:
            if isinstance(item, str) and item.strip():
                try:
                    compiled.append(re.compile(item))
                except re.error:
                    pass
    if not compiled:
        return errs
    for slot in ("worker", "review", "title"):
        val = obj.get(slot)
        model = val.get("model") if isinstance(val, dict) else None
        if isinstance(model, str) and any(rx.search(model) for rx in compiled):
            errs.append(f"{label} '{slot}.model' matches a forbidden pattern: {model}")
    fallbacks = obj.get("fallbacks")
    if isinstance(fallbacks, list):
        for idx, item in enumerate(fallbacks):
            if isinstance(item, str) and any(rx.search(item) for rx in compiled):
                errs.append(
                    f"{label} 'fallbacks[{idx}]' matches a forbidden pattern: {item}"
                )
    return errs


def _validate_models_schema(obj, label: str) -> list:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    errs = []
    allowed_keys = {
        "mode_policy",
        "worker",
        "review",
        "title",
        "fallbacks",
        "forbidden",
    }
    unknown_keys = set(obj) - allowed_keys
    if unknown_keys:
        errs.append(f"{label} has unknown key(s): {', '.join(sorted(unknown_keys))}")
    if (
        "mode_policy" in obj
        and obj["mode_policy"] is not None
        and not isinstance(obj["mode_policy"], str)
    ):
        errs.append(f"{label} 'mode_policy' must be a string")
    errs.extend(_validate_models_slots(obj, label))
    errs.extend(_validate_models_lists(obj, label))
    errs.extend(_validate_models_forbidden(obj, label))
    return errs


class _Manifest:
    def __init__(self, path, bucket, missing_msg, invalid_prefix, validate_fn):
        self.path = path
        self.bucket = bucket
        self.missing_msg = missing_msg
        self.invalid_prefix = invalid_prefix
        self.validate_fn = validate_fn

    def load(self):
        cache = runtime.validation_cache()
        cache_key = str(self.path)
        if cache is not None:
            bucket = cache.setdefault(self.bucket, {})
            hit = bucket.get(cache_key)
            if hit is not None:
                obj, err = hit
                return (copy.deepcopy(obj), err) if obj is not None else (None, err)
        if not self.path.is_file():
            result = (None, self.missing_msg)
        else:
            try:
                obj = strict_json_loads(runtime.core().read_utf8(self.path))
            except Exception as exc:
                result = (None, f"{self.invalid_prefix}: {exc}")
            else:
                errs = self.validate_fn(obj)
                result = (None, "; ".join(errs)) if errs else (obj, "")
        if cache is not None:
            cache.setdefault(self.bucket, {})[cache_key] = result
        obj, err = result
        return (copy.deepcopy(obj), err) if obj is not None else (None, err)


def _load_cached_manifest(
    path, cache_bucket: str, missing_msg: str, invalid_prefix: str, validate_fn
):
    return _Manifest(
        path, cache_bucket, missing_msg, invalid_prefix, validate_fn
    ).load()


def load_dotagents_models(dot_root):
    base_path = dot_root / ".agents" / "models.json"
    return _load_cached_manifest(
        base_path,
        "models",
        f"Missing models manifest: {to_slash(base_path)}",
        f"Invalid JSON in {to_slash(base_path)}",
        lambda obj: _validate_models_schema(obj, "dotagents/.agents/models.json"),
    )


_LOCAL_SLOT_FIELDS = {
    "provider": "str",
    "model": "str",
    "base_model": "str",
    "fallback_base_model": "str",
    "num_ctx": "pos_int",
    "num_predict": "pos_int",
    "temperature": "num",
    "top_p": "unit_num",
    "top_k": "int_ge_neg1",
    "min_p": "zero_unit_num",
    "reasoning_effort": "effort",
}
_VALID_REASONING_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh"}
_LOCAL_ALLOWED_MODEL_PREFIXES = ("basalt/", "strata/", "ollama/")
_LOCAL_VALID_ENGINES = {"basalt", "strata", "ollama"}
_LOCAL_VALID_PLE_IO = {"direct", "ram"}
_LOCAL_VALID_VISION = {"off", "dynamic", "cpu"}
_LOCAL_RUNTIME_INT_FIELDS = (
    "max_loaded_models",
    "num_parallel",
    "min_free_vram_mib",
    "min_free_ram_mib",
    "min_steady_free_ram_mib",
    "max_vram_mib",
)
_LOCAL_PROMPT_ROLES = ("orchestrator", "coder", "reviewer")


def _is_pos_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _validate_local_slot_field(item, kind: str, label: str, slot: str, key: str) -> str:
    is_num = (
        not isinstance(item, bool)
        and isinstance(item, (int, float))
        and (isinstance(item, int) or math.isfinite(item))
    )
    if kind == "str" and (not isinstance(item, str) or not item.strip()):
        return f"{label} '{slot}.{key}' must be a non-empty string"
    if kind == "pos_int" and not _is_pos_int(item):
        return f"{label} '{slot}.{key}' must be a positive integer"
    if kind == "num" and (not is_num or item < 0):
        return f"{label} '{slot}.{key}' must be a non-negative number"
    if kind == "unit_num" and (not is_num or item <= 0 or item > 1):
        return f"{label} '{slot}.{key}' must be in (0, 1]"
    if kind == "zero_unit_num" and (not is_num or item < 0 or item > 1):
        return f"{label} '{slot}.{key}' must be in [0, 1]"
    if kind == "int_ge_neg1" and (
        isinstance(item, bool) or not isinstance(item, int) or item < -1
    ):
        return f"{label} '{slot}.{key}' must be an integer >= -1"
    if kind == "effort" and (
        not isinstance(item, str) or item not in _VALID_REASONING_EFFORTS
    ):
        return (
            f"{label} '{slot}.{key}' must be one of {sorted(_VALID_REASONING_EFFORTS)}"
        )
    return ""


def _validate_local_slot(val, label: str, slot: str) -> list:
    if not isinstance(val, dict):
        return [f"{label} '{slot}' must be an object"]
    errs = []
    unknown = set(val) - set(_LOCAL_SLOT_FIELDS)
    if unknown:
        errs.append(
            f"{label} '{slot}' has unknown field(s): {', '.join(sorted(unknown))}"
        )
    for key, kind in _LOCAL_SLOT_FIELDS.items():
        if key not in val or val[key] is None:
            continue
        msg = _validate_local_slot_field(val[key], kind, label, slot, key)
        if msg:
            errs.append(msg)
    model = val.get("model")
    if not isinstance(model, str) or not model.strip():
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
        not isinstance(val.get("base_model"), str)
        or not val.get("base_model", "").strip()
    ):
        errs.append(f"{label} '{slot}.base_model' must be a non-empty string")
    return errs


def _validate_loopback_url(url_val, label: str, key: str, errs: list):
    if not isinstance(url_val, str) or not url_val.strip():
        return
    text = url_val
    valid = not any(ch.isspace() for ch in text) and ";" not in text
    try:
        parsed = urllib.parse.urlparse(text)
        port = parsed.port
        if valid:
            if parsed.scheme not in ("http", "https") or parsed.hostname not in (
                "127.0.0.1",
                "localhost",
                "::1",
            ):
                valid = False
            elif parsed.params or parsed.netloc.endswith(":"):
                valid = False
            elif port is not None and not (1 <= port <= 65535):
                valid = False
            elif (
                parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or parsed.path not in ("", "/")
                or "?" in text
                or "#" in text
            ):
                valid = False
    except ValueError:
        valid = False
    if not valid:
        errs.append(f"{label} 'runtime.{key}' must be an http(s) loopback URL")


_LOCAL_RUNTIME_STRING_FIELDS = (
    "api_host",
    "ollama_host",
    "strata_profile",
    "drafter",
    "kv_cache_type",
    "keep_alive",
)


_LOCAL_BASALT_INT_FIELDS = {
    "vram_reserve_mib": 0,
    "ram_reserve_mib": 0,
    "checkpoint_pool_mib": 0,
    "prompt_cache": 1,
    "ple_row_cache": 1,
    "adapt_every": 1,
    "max_running": 1,
    "thinking_max_codeblocks": 1,
    "thinking_loop_tokens": 1,
}
_LOCAL_BASALT_NUM_BOUNDS = {
    "prefill_cpu_share": (0.0, 1.0),
    "thinking_temperature": (0.0, 2.0),
}
_LOCAL_BASALT_BOOL_FIELDS = ("force_call_on_reopen", "fit_max_tokens")


def _validate_local_basalt_subobject(obj: dict, label: str) -> list:
    errs = []
    allowed = (
        set(_LOCAL_BASALT_INT_FIELDS)
        | set(_LOCAL_BASALT_NUM_BOUNDS)
        | set(_LOCAL_BASALT_BOOL_FIELDS)
        | {"totals_file"}
    )
    unknown = set(obj) - allowed
    if unknown:
        errs.append(
            f"{label} 'runtime.basalt' has unknown key(s): {', '.join(sorted(unknown))}"
        )
    for key, min_v in _LOCAL_BASALT_INT_FIELDS.items():
        if key in obj and (
            isinstance(obj[key], bool)
            or not isinstance(obj[key], int)
            or obj[key] < min_v
        ):
            errs.append(f"{label} 'runtime.basalt.{key}' must be an integer >= {min_v}")
    for key, (lo, hi) in _LOCAL_BASALT_NUM_BOUNDS.items():
        if key not in obj:
            continue
        val = obj[key]
        if (
            isinstance(val, bool)
            or not isinstance(val, (int, float))
            or (not isinstance(val, int) and not math.isfinite(val))
            or val < lo
            or val > hi
        ):
            errs.append(
                f"{label} 'runtime.basalt.{key}' must be a number in [{lo}, {hi}]"
            )
    for key in _LOCAL_BASALT_BOOL_FIELDS:
        if key in obj and not isinstance(obj[key], bool):
            errs.append(f"{label} 'runtime.basalt.{key}' must be a boolean")
    if "totals_file" in obj and (
        not isinstance(obj["totals_file"], str) or not obj["totals_file"].strip()
    ):
        errs.append(f"{label} 'runtime.basalt.totals_file' must be a non-empty string")
    return errs


def _validate_local_compaction_subobject(obj: dict, label: str) -> list:
    errs = []
    unknown = set(obj) - {"auto", "background", "buffer", "keep"}
    if unknown:
        errs.append(
            f"{label} 'runtime.compaction' has unknown key(s): {', '.join(sorted(unknown))}"
        )
    for key in ("auto", "background"):
        if key in obj and not isinstance(obj[key], bool):
            errs.append(f"{label} 'runtime.compaction.{key}' must be a boolean")
    if "buffer" in obj and (
        not isinstance(obj["buffer"], str) or not obj["buffer"].strip()
    ):
        errs.append(f"{label} 'runtime.compaction.buffer' must be a non-empty string")
    if "keep" in obj:
        keep = obj["keep"]
        if not isinstance(keep, dict):
            errs.append(f"{label} 'runtime.compaction.keep' must be an object")
        else:
            unknown_keep = set(keep) - {"tokens"}
            if unknown_keep:
                errs.append(
                    f"{label} 'runtime.compaction.keep' has unknown key(s): "
                    f"{', '.join(sorted(unknown_keep))}"
                )
            if "tokens" in keep and not _is_pos_int(keep["tokens"]):
                errs.append(
                    f"{label} 'runtime.compaction.keep.tokens' must be a positive integer"
                )
    return errs


def _validate_local_runtime_subobjects(rt: dict, label: str) -> list:
    errs = []
    for sub, keys in (
        ("tool_output", ("max_lines", "max_bytes")),
        ("steps", ("orchestrator", "worker", "review")),
    ):
        if sub not in rt:
            continue
        obj = rt[sub]
        if not isinstance(obj, dict):
            errs.append(f"{label} 'runtime.{sub}' must be an object")
            continue
        unknown = set(obj) - set(keys)
        if unknown:
            errs.append(
                f"{label} 'runtime.{sub}' has unknown key(s): "
                f"{', '.join(sorted(unknown))}"
            )
        for k in keys:
            if k in obj and not _is_pos_int(obj[k]):
                errs.append(f"{label} 'runtime.{sub}.{k}' must be a positive integer")
    for sub, validator in (
        ("compaction", _validate_local_compaction_subobject),
        ("basalt", _validate_local_basalt_subobject),
    ):
        if sub not in rt:
            continue
        obj = rt[sub]
        if not isinstance(obj, dict):
            errs.append(f"{label} 'runtime.{sub}' must be an object")
            continue
        errs.extend(validator(obj, label))
    return errs


_LOCAL_RUNTIME_ENUMS = (
    ("engine", _LOCAL_VALID_ENGINES),
    ("ple_io", _LOCAL_VALID_PLE_IO),
    ("vision", _LOCAL_VALID_VISION),
)
_LOCAL_RUNTIME_ALLOWED_KEYS = frozenset(
    {
        "engine",
        "api_host",
        "ollama_host",
        "strata_profile",
        "ple_io",
        "drafter",
        "flash_attention",
        "kv_cache_type",
        "keep_alive",
        "idle_unload_sec",
        "vision",
        "mcp_servers",
        "compaction",
        "basalt",
        "tool_output",
        "steps",
        *_LOCAL_RUNTIME_INT_FIELDS,
    }
)


def _validate_local_runtime_scalars(rt: dict, label: str) -> list:
    errs = []
    for key, valid in _LOCAL_RUNTIME_ENUMS:
        if key in rt and (not isinstance(rt[key], str) or rt[key] not in valid):
            errs.append(f"{label} 'runtime.{key}' must be one of {sorted(valid)}")
    if "idle_unload_sec" in rt:
        u = rt["idle_unload_sec"]
        if isinstance(u, bool) or not isinstance(u, int) or u < 0:
            errs.append(f"{label} 'runtime.idle_unload_sec' must be an integer >= 0")
    if "mcp_servers" in rt:
        servers = rt["mcp_servers"]
        if not isinstance(servers, list) or any(
            not isinstance(s, str) or not s.strip() for s in servers
        ):
            errs.append(
                f"{label} 'runtime.mcp_servers' must be a list of non-empty strings"
            )
        elif len(set(servers)) != len(servers):
            errs.append(f"{label} 'runtime.mcp_servers' must not contain duplicates")
    for key in _LOCAL_RUNTIME_INT_FIELDS:
        if key in rt and not _is_pos_int(rt[key]):
            errs.append(f"{label} 'runtime.{key}' must be a positive integer")
    if "flash_attention" in rt and not isinstance(rt["flash_attention"], bool):
        errs.append(f"{label} 'runtime.flash_attention' must be a boolean")
    for key in _LOCAL_RUNTIME_STRING_FIELDS:
        if key in rt and (not isinstance(rt[key], str) or not rt[key].strip()):
            errs.append(f"{label} 'runtime.{key}' must be a non-empty string")
    return errs


def _validate_local_runtime(rt, label: str) -> list:
    if not isinstance(rt, dict):
        return [f"{label} 'runtime' must be an object"]
    errs = []
    unknown = set(rt) - _LOCAL_RUNTIME_ALLOWED_KEYS
    if unknown:
        errs.append(
            f"{label} 'runtime' has unknown key(s): {', '.join(sorted(unknown))}"
        )
    errs.extend(_validate_local_runtime_scalars(rt, label))
    for url_key in ("api_host", "ollama_host"):
        _validate_loopback_url(rt.get(url_key), label, url_key, errs)
    errs.extend(_validate_local_runtime_subobjects(rt, label))
    return errs


def _validate_local_engine_matches(obj: dict, label: str) -> list:
    rt = obj.get("runtime")
    if not isinstance(rt, dict):
        return []
    if "engine" not in rt or rt.get("engine") is None:
        engine = "ollama"
    else:
        engine = rt.get("engine")
        if not isinstance(engine, str) or engine not in _LOCAL_VALID_ENGINES:
            return []
    errs = []
    for slot in ("orchestrator", "worker", "review", "title"):
        val = obj.get(slot)
        if not isinstance(val, dict):
            continue
        provider = val.get("provider")
        if (
            isinstance(provider, str)
            and provider.strip()
            and provider.strip() != engine
        ):
            errs.append(
                f"{label} '{slot}.provider' must match runtime.engine '{engine}'"
            )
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
    allowed = {
        "mode_policy",
        "orchestrator",
        "worker",
        "review",
        "title",
        "runtime",
        "forbidden",
    }
    unknown = set(obj) - allowed
    if unknown:
        errs.append(f"{label} has unknown key(s): {', '.join(sorted(unknown))}")
    if "mode_policy" in obj and (
        not isinstance(obj["mode_policy"], str) or not obj["mode_policy"].strip()
    ):
        errs.append(f"{label} 'mode_policy' must be a non-empty string")
    for slot in ("orchestrator", "worker", "review", "title"):
        if slot not in obj:
            errs.append(f"{label} missing '{slot}'")
        else:
            errs.extend(_validate_local_slot(obj[slot], label, slot))
    if "runtime" not in obj:
        errs.append(f"{label} missing 'runtime'")
    else:
        errs.extend(_validate_local_runtime(obj["runtime"], label))
    errs.extend(_validate_local_engine_matches(obj, label))
    compiled_forb = []
    forb = obj.get("forbidden")
    if not isinstance(forb, list):
        errs.append(f"{label} 'forbidden' must be a list")
    else:
        for idx, item in enumerate(forb):
            if not isinstance(item, str) or not item.strip():
                errs.append(f"{label} 'forbidden[{idx}]' must be a non-empty string")
                continue
            try:
                compiled_forb.append(re.compile(item))
            except re.error as exc:
                errs.append(f"{label} 'forbidden[{idx}]' is not a valid regex: {exc}")
    for slot in ("orchestrator", "worker", "review", "title"):
        slot_obj = obj.get(slot)
        if not isinstance(slot_obj, dict):
            continue
        for field in ("model", "base_model", "fallback_base_model"):
            value = slot_obj.get(field)
            if isinstance(value, str) and any(rx.search(value) for rx in compiled_forb):
                errs.append(
                    f"{label} '{slot}.{field}' matches a forbidden pattern: {value}"
                )
    return errs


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


def _validate_str_map(value, label: str) -> list:
    if not isinstance(value, dict):
        return [f"{label} must be an object"]
    errs = []
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip():
            errs.append(f"{label} has an empty key")
            continue
        if not isinstance(item, str) or not item.strip():
            errs.append(f"{label}.{key} must be a non-empty string")
    return errs


def _validate_mcp_requires_env(spec: dict, sp: str, errs: list):
    if "requires_env" not in spec:
        return
    req = spec["requires_env"]
    if not isinstance(req, list):
        errs.append(f"{sp} 'requires_env' must be a list")
        return
    for idx, var in enumerate(req):
        if not isinstance(var, str) or not var.strip():
            errs.append(f"{sp} 'requires_env[{idx}]' must be a non-empty string")
        elif not runtime.MCP_ENV_VAR_RE.match(var):
            errs.append(
                f"{sp} 'requires_env[{idx}]' must be an environment variable name"
            )


def _validate_mcp_command_spec(spec: dict, sp: str, errs: list):
    cmd = spec.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        errs.append(f"{sp} 'command' must be a non-empty string")
    if "headers" in spec:
        errs.append(f"{sp} stdio server must not define 'headers'")
    if "args" in spec:
        args = spec["args"]
        if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
            errs.append(f"{sp} 'args' must be a list of strings")
    if "env" in spec:
        errs.extend(_validate_str_map(spec["env"], f"{sp} 'env'"))


_MCP_URL_PLACEHOLDER_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
_MCP_URL_PORT_PLACEHOLDER_RE = re.compile(r":\$\{[A-Za-z_][A-Za-z0-9_]*\}")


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
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False
        if parsed.netloc.endswith(":"):
            return False
        hostname = parsed.hostname
        port = parsed.port
        if not hostname:
            return False
        if port is not None and not (1 <= port <= 65535):
            return False
    except ValueError:
        return False
    return True


def _validate_mcp_remote_spec(spec: dict, sp: str, errs: list):
    url = spec.get("url")
    if not isinstance(url, str) or not url.strip():
        errs.append(f"{sp} 'url' must be a non-empty string")
    elif not _is_valid_remote_mcp_url(url):
        errs.append(f"{sp} 'url' must be an http(s) URL")
    for banned in ("args", "env"):
        if banned in spec:
            errs.append(f"{sp} remote server must not define '{banned}'")
    if "headers" in spec:
        errs.extend(_validate_str_map(spec["headers"], f"{sp} 'headers'"))


def _validate_mcp_entry(name, spec, label: str) -> list:
    sp = f"{label} '{name}'"
    if not isinstance(name, str) or not name.strip():
        return [f"{label} has an empty server name"]
    if not isinstance(spec, dict):
        return [f"{sp} must be a JSON object"]
    errs = []
    unknown = set(spec) - {
        "enabled",
        "requires_env",
        "command",
        "args",
        "env",
        "url",
        "headers",
    }
    if unknown:
        errs.append(f"{sp} has unknown key(s): {', '.join(sorted(unknown))}")
    if "enabled" in spec and not isinstance(spec["enabled"], bool):
        errs.append(f"{sp} 'enabled' must be a boolean")
    _validate_mcp_requires_env(spec, sp, errs)
    has_cmd, has_url = "command" in spec, "url" in spec
    if has_cmd == has_url:
        errs.append(f"{sp} must define exactly one of 'command' or 'url'")
    elif has_cmd:
        _validate_mcp_command_spec(spec, sp, errs)
    else:
        _validate_mcp_remote_spec(spec, sp, errs)
    return errs


def _validate_mcp_schema(obj, label: str) -> list:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    errs = []
    for name, spec in obj.items():
        errs.extend(_validate_mcp_entry(name, spec, label))
    return errs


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
        if not isinstance(spec, dict):
            continue
        if spec.get("enabled") is False:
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
