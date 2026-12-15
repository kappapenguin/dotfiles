"""Frontmatter, rules, manifest schemas/loaders, and MCP resolution."""

import copy
import json
import os
import re

from . import runtime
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
            hit = cache[self.bucket].get(cache_key)
            if hit is not None:
                obj, err = hit
                return (copy.deepcopy(obj), err) if obj is not None else (None, err)
        if not self.path.is_file():
            result = (None, self.missing_msg)
        else:
            try:
                obj = json.loads(runtime.core().read_utf8(self.path))
            except Exception as exc:
                result = (None, f"{self.invalid_prefix}: {exc}")
            else:
                errs = self.validate_fn(obj)
                result = (None, "; ".join(errs)) if errs else (obj, "")
        if cache is not None:
            cache[self.bucket][cache_key] = result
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


def _validate_mcp_remote_spec(spec: dict, sp: str, errs: list):
    url = spec.get("url")
    if not isinstance(url, str) or not url.strip():
        errs.append(f"{sp} 'url' must be a non-empty string")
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
        lookup = lambda var: (
            os.environ.get(var, "") if var in os.environ else win_env.get(var, "")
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
