"""Local inference preflight checks, tool-call smoke tests, and provisioning."""

import sys
import tempfile
import time
from pathlib import Path

from . import runtime
from .jsonc import strict_json_loads
from .manifests import _is_strict_int
from .opencode import _strip_provider_prefix


def _strict_model_names(items, key: str) -> set:
    names = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            names.add(value.strip())
    return names


def _required_ollama_aliases(manifest: dict) -> list:
    lm = runtime.local_mode_mod()
    aliases = []
    for role in lm._LOCAL_SLOTS:
        model_id = str((manifest.get(role) or {}).get("model") or "")
        if not model_id.startswith("ollama/"):
            continue
        alias = _strip_provider_prefix(model_id)
        if alias and alias not in aliases:
            aliases.append(alias)
    return aliases


def _ollama_model_on_gpu(model) -> bool:
    if not isinstance(model, dict):
        return False
    size = model.get("size")
    size_vram = model.get("size_vram")
    return (
        _is_strict_int(size)
        and size > 0
        and _is_strict_int(size_vram)
        and size_vram == size
    )


def _check_ollama_ps_and_vram(vram: dict, ps_models: list, rt: dict) -> list:
    checks = []
    min_vram = int(rt.get("min_free_vram_mib", 13500))
    max_vram = int(rt.get("max_vram_mib", 14100))
    max_loaded = int(rt.get("max_loaded_models", 1))
    ollama_vram = sum(
        m["size_vram"]
        for m in ps_models
        if isinstance(m, dict)
        and _is_strict_int(m.get("size_vram"))
        and m["size_vram"] >= 0
    ) // (1024 * 1024)
    if vram:
        reclaimable = min(vram["used_vram_mib"], ollama_vram)
        eff_free = vram["free_vram_mib"] + reclaimable
        checks.append(
            (
                eff_free >= min_vram,
                f"VRAM effective_free={eff_free} MiB (free={vram['free_vram_mib']}, ollama={ollama_vram}, min={min_vram} MiB)",
            )
        )
    else:
        checks.append((False, "nvidia-smi not found or GPU unreadable"))
    if ps_models:
        checks.append(
            (
                len(ps_models) <= max_loaded,
                f"Ollama loaded models={len(ps_models)} (max {max_loaded})",
            )
        )
        no_spill = all(_ollama_model_on_gpu(m) for m in ps_models)
        checks.append((no_spill, "Ollama loaded models 100% GPU (0% CPU spill)"))
        checks.append(
            (
                ollama_vram <= max_vram,
                f"Ollama VRAM={ollama_vram} MiB (max {max_vram} MiB)",
            )
        )
    return checks


def _slot_wire_id(slot) -> str:
    if not isinstance(slot, dict):
        return ""
    base = slot.get("base_model")
    if isinstance(base, str) and base.strip():
        return base.strip()
    model = slot.get("model")
    return (
        _strip_provider_prefix(model.strip()).strip()
        if isinstance(model, str)
        else ""
    )


def _required_external_wire_ids(manifest: dict) -> list:
    lm = runtime.local_mode_mod()
    ids = []
    for role in lm._LOCAL_SLOTS:
        wid = _slot_wire_id(manifest.get(role))
        if wid and wid not in ids:
            ids.append(wid)
    return ids


def _probe_external_engine(manifest: dict) -> tuple:
    lm = runtime.local_mode_mod()
    rt = manifest.get("runtime") or {}
    engine = lm._engine_kind(manifest)
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    loaded, detail, served_ids, models_err = False, "", set(), ""
    if engine == "strata":
        basalt_ok, basalt_h = lm._is_basalt_loaded(host)
        if basalt_ok or isinstance(basalt_h, dict):
            return (
                False,
                "Basalt is serving on api_host; stop Basalt first",
                set(),
                "",
            )
    if engine == "basalt":
        try:
            h = lm._http_json(f"{host}/health", timeout=3)
        except lm._HTTP_ERRORS as exc:
            return False, f"unreachable ({exc})", set(), ""
        if not isinstance(h, dict) or not isinstance(h.get("loaded"), bool):
            return False, "invalid /health response", set(), ""
        loaded = h["loaded"]
        detail = f"loaded={loaded}"
        if not loaded:
            return loaded, detail, served_ids, models_err
    try:
        models_payload = lm._http_json(f"{host}/v1/models", timeout=3)
        data = models_payload.get("data") if isinstance(models_payload, dict) else None
        served_ids = _strict_model_names(data, "id")
        if engine != "basalt":
            loaded = bool(served_ids)
            detail = f"models={len(served_ids)}"
        elif not served_ids:
            models_err = "empty model list"
    except lm._HTTP_ERRORS as exc:
        models_err = str(exc)
        if engine != "basalt":
            detail = f"unreachable ({exc})"
    return loaded, detail, served_ids, models_err


def _check_external_engine_preflight(
    manifest: dict, vram: dict, ram: dict, ollama_ps: list
) -> list:
    lm = runtime.local_mode_mod()
    rt = manifest.get("runtime") or {}
    engine = lm._engine_kind(manifest)
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    loaded, detail, served_ids, models_err = lm._probe_external_engine(manifest)
    checks = []
    max_vram = int(rt.get("max_vram_mib", 15100))
    min_vram = int(rt.get("min_free_vram_mib", 13500))
    if not vram:
        checks.append((False, "nvidia-smi not found or GPU unreadable"))
    elif loaded:
        checks.append(
            (
                vram["used_vram_mib"] <= max_vram,
                f"VRAM warm used={vram['used_vram_mib']} MiB (max {max_vram} MiB)",
            )
        )
    else:
        checks.append(
            (
                vram["free_vram_mib"] >= min_vram,
                f"VRAM cold free={vram['free_vram_mib']} MiB (min {min_vram} MiB)",
            )
        )
    min_ram = int(
        rt.get("min_steady_free_ram_mib", 1536)
        if loaded
        else rt.get("min_free_ram_mib", 12288)
    )
    checks.append(
        (
            ram["free_ram_mib"] >= min_ram,
            f"RAM {'warm' if loaded else 'cold'} free={ram['free_ram_mib']} MiB (min {min_ram} MiB)",
        )
    )
    checks.append(
        (not ollama_ps, f"No Ollama VRAM collision (loaded={len(ollama_ps)})")
    )
    checks.append((loaded, f"{engine} server ready at {host} ({detail})"))
    if loaded and engine == "basalt" and (models_err or not served_ids):
        reason = models_err or "empty model list"
        checks.append((False, f"{engine} /v1/models failed: {reason}"))
    if loaded:
        for wid in _required_external_wire_ids(manifest):
            checks.append((wid in served_ids, f"{engine} wire model exposed: {wid}"))
    return checks


def check_preflight(manifest: dict) -> tuple:
    lm = runtime.local_mode_mod()
    rt = manifest.get("runtime") or {}
    ollama_host = str(rt.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/")
    vram = lm.query_gpu_vram_mib()
    ram = lm.query_system_memory_mib()
    ps_models, tags_names, ollama_err = [], set(), ""
    is_external = lm._engine_kind(manifest) in ("basalt", "strata")
    try:
        if not is_external:
            tags_payload = lm._http_json(f"{ollama_host}/api/tags", timeout=1)
            tags_models = (
                tags_payload.get("models") if isinstance(tags_payload, dict) else None
            )
            tags_names = _strict_model_names(tags_models, "name")
        ps_payload = lm._http_json(f"{ollama_host}/api/ps", timeout=1)
        ps_raw = ps_payload.get("models") if isinstance(ps_payload, dict) else None
        ps_models = (
            [m for m in ps_raw if isinstance(m, dict)]
            if isinstance(ps_raw, list)
            else []
        )
    except lm._HTTP_ERRORS as exc:
        ollama_err = str(exc)
    if is_external:
        checks = lm._check_external_engine_preflight(manifest, vram, ram, ps_models)
        return all(ok for ok, _ in checks), checks
    min_ram = int(rt.get("min_free_ram_mib", 6144))
    checks = _check_ollama_ps_and_vram(vram, ps_models, rt)
    api_host = str(rt.get("api_host") or "").rstrip("/")
    if api_host:
        ext_loaded, health = lm._is_basalt_loaded(api_host)
        if not ext_loaded and health is None:
            try:
                payload = lm._http_json(f"{api_host}/v1/models", timeout=1)
                data = payload.get("data") if isinstance(payload, dict) else None
                ext_loaded = bool(_strict_model_names(data, "id"))
            except lm._HTTP_ERRORS:
                ext_loaded = False
        checks.append(
            (not ext_loaded, f"No external api_host VRAM collision at {api_host}")
        )
    checks.append(
        (
            ram["free_ram_mib"] >= min_ram,
            f"RAM free={ram['free_ram_mib']} MiB / total={ram['total_ram_mib']} MiB (min {min_ram} MiB)",
        )
    )
    if ollama_err:
        checks.append((False, f"Ollama unreachable at {ollama_host}: {ollama_err}"))
    else:
        for alias in _required_ollama_aliases(manifest):
            present = alias in tags_names or f"{alias}:latest" in tags_names
            checks.append((present, f"Ollama model ready: {alias}"))
    return all(ok for ok, _ in checks), checks


def _validate_ping_tool_calls(calls: list) -> bool:
    if not isinstance(calls, list) or not calls or not isinstance(calls[0], dict):
        return False
    fn = calls[0].get("function")
    if not isinstance(fn, dict) or fn.get("name") != "ping":
        return False
    raw_args = fn.get("arguments")
    try:
        parsed = strict_json_loads(raw_args) if isinstance(raw_args, str) else raw_args
    except (TypeError, ValueError):
        return False
    return isinstance(parsed, dict) and isinstance(parsed.get("value"), str)


def _smoke_test_tool_call(host: str, model_id: str, effort: str = "none") -> tuple:
    lm = runtime.local_mode_mod()
    max_tok = (
        2048 if effort in ("high", "xhigh") else (512 if effort != "none" else 256)
    )
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Call ping with value 'ok'."}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "ping",
                    "description": "Echo a value",
                    "parameters": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                    },
                },
            }
        ],
        "tool_choice": "required",
        "reasoning_effort": effort,
        "stream": False,
        "max_tokens": max_tok,
    }
    try:
        t0 = time.perf_counter()
        res = lm._http_json(f"{host}/v1/chat/completions", payload=payload, timeout=120)
        dt = round(time.perf_counter() - t0, 2)
        if not isinstance(res, dict):
            return False, f"{model_id} (effort={effort}): invalid response ({dt}s)"
        choices = res.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else {}
        first = first if isinstance(first, dict) else {}
        msg = first.get("message")
        msg = msg if isinstance(msg, dict) else {}
        calls = msg.get("tool_calls")
        calls = calls if isinstance(calls, list) else []
        valid = _validate_ping_tool_calls(calls)
        return (
            valid,
            f"{model_id} (effort={effort}): tool_calls={len(calls)} valid={valid} ({dt}s)",
        )
    except Exception as exc:
        return False, f"{model_id} (effort={effort}): tool_call smoke error: {exc}"


def _provision_external_models(
    manifest: dict, skip_preflight: bool = False, sync_cfg: bool = False
) -> int:
    lm = runtime.local_mode_mod()
    rt = manifest.get("runtime") or {}
    stopped = False
    if lm._engine_kind(manifest) == "basalt":
        _, cfg_path = lm._resolve_basalt_paths()
        if sync_cfg or not cfg_path.is_file():
            try:
                changed, _ = lm.sync_basalt_config(manifest, cfg_path)
            except (OSError, ValueError) as exc:
                print(f"[ERROR] Failed to sync Basalt config: {exc}", file=sys.stderr)
                return 1
            if changed:
                print(f"[UPDATED] Basalt config synced: {cfg_path}")
                lm._stop_local_servers(manifest)
                stopped = True
    ok_srv, err = lm._ensure_local_server(
        manifest, skip_preflight=skip_preflight, reclaim_grace=stopped
    )
    if not ok_srv:
        print(f"[ERROR] {err}", file=sys.stderr)
        return 1
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    default_id = _slot_wire_id(manifest.get("worker"))
    pairs = []
    for role in lm._LOCAL_SLOTS:
        slot = manifest.get(role) if isinstance(manifest.get(role), dict) else {}
        mid = _slot_wire_id(slot) or default_id
        eff = slot.get("reasoning_effort")
        if mid and isinstance(eff, str) and eff.strip():
            pair = (mid, eff.strip())
            if pair not in pairs:
                pairs.append(pair)
    wire_ids = _required_external_wire_ids(manifest)
    if not pairs:
        if not wire_ids:
            print(
                "[ERROR] Missing base_model for external engine provision",
                file=sys.stderr,
            )
            return 1
        pairs = [(wid, eff) for wid in wire_ids for eff in ("none", "low")]
    else:
        covered = {mid for mid, _eff in pairs}
        for wid in wire_ids:
            if wid not in covered:
                pairs.append((wid, "none"))
    all_ok = True
    for mid, effort in pairs:
        ok, detail = lm._smoke_test_tool_call(host, mid, effort=effort)
        print(f"[{'PASS' if ok else 'FAIL'}] {detail}")
        all_ok = all_ok and ok
    return 0 if all_ok else 1


def _provision_ollama_alias(
    role: str,
    slot: dict,
    alias: str,
    use_fallback_root: bool,
    ollama_exe: str,
    host: str,
    ollama_env: dict,
    existing: set,
    pull: bool,
) -> int:
    lm = runtime.local_mode_mod()
    fb = use_fallback_root and role == "orchestrator"
    key = "fallback_base_model" if fb else "base_model"
    base = slot.get(key)
    if not isinstance(base, str) or not base.strip():
        print(f"[ERROR] Missing {key} for slot '{role}'", file=sys.stderr)
        return 1
    if base not in existing and f"{base}:latest" not in existing:
        if not pull:
            print(
                f"[ERROR] Base model missing: {base} (re-run with --pull)",
                file=sys.stderr,
            )
            return 1
        if (
            lm.subprocess.run([ollama_exe, "pull", base], env=ollama_env).returncode
            != 0
        ):
            return 1
        existing.add(base)
        existing.add(f"{base}:latest")
    mf = lm.build_modelfile(slot, use_fallback=fb)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", suffix=".Modelfile", delete=False
    ) as tmp:
        tmp.write(mf)
        tmp_path = Path(tmp.name)
    try:
        rc = lm.subprocess.run(
            [ollama_exe, "create", alias, "-f", str(tmp_path)], env=ollama_env
        ).returncode
    finally:
        tmp_path.unlink(missing_ok=True)
    if rc != 0:
        return rc
    ok, detail = lm._smoke_test_tool_call(host, alias)
    print(f"[{'PASS' if ok else 'WARN'}] {detail}")
    return 0


def _provision_ollama_models(
    manifest: dict, pull: bool, use_fallback_root: bool
) -> int:
    lm = runtime.local_mode_mod()
    rt = manifest.get("runtime") or {}
    host = str(rt.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/")
    ollama_exe = lm.shutil.which("ollama")
    if not ollama_exe:
        print("[ERROR] ollama executable not found in PATH", file=sys.stderr)
        return 1
    ok_srv, tags_or_err = lm._ensure_ollama_server(manifest)
    if not ok_srv:
        print(f"[ERROR] {tags_or_err}", file=sys.stderr)
        return 1
    ollama_env = lm.build_ollama_env(manifest)
    tags_models = tags_or_err.get("models") if isinstance(tags_or_err, dict) else None
    existing = _strict_model_names(tags_models, "name")
    seen = set()
    for role in lm._LOCAL_SLOTS:
        slot = manifest.get(role) or {}
        model_id = str(slot.get("model") or "")
        if not model_id.startswith("ollama/"):
            continue
        alias = _strip_provider_prefix(model_id)
        if not alias or alias in seen:
            continue
        seen.add(alias)
        rc = _provision_ollama_alias(
            role,
            slot,
            alias,
            use_fallback_root,
            ollama_exe,
            host,
            ollama_env,
            existing,
            pull,
        )
        if rc != 0:
            return rc
    return 0


def provision_models(
    manifest: dict,
    pull: bool = False,
    use_fallback_root: bool = False,
    skip_preflight: bool = False,
    sync_cfg: bool = False,
) -> int:
    lm = runtime.local_mode_mod()
    if lm._engine_kind(manifest) in ("basalt", "strata"):
        return _provision_external_models(
            manifest, skip_preflight=skip_preflight, sync_cfg=sync_cfg
        )
    return _provision_ollama_models(manifest, pull, use_fallback_root)
