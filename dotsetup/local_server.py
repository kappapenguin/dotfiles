"""Local inference server lifecycle (Basalt, Strata, Ollama start/stop/evict)."""

import os
import subprocess
import urllib.parse
from pathlib import Path

from . import runtime
from .paths import get_home_dir


def _is_basalt_loaded(host: str) -> tuple:
    lm = runtime.local_mode_mod()
    try:
        h = lm._http_json(f"{host}/health", timeout=3)
    except lm._HTTP_ERRORS:
        return False, None
    if not isinstance(h, dict) or not isinstance(h.get("loaded"), bool):
        return False, None
    return h["loaded"], h


def _evict_conflicting_vram(manifest: dict) -> list:
    lm = runtime.local_mode_mod()
    rt = manifest.get("runtime") or {}
    ollama_host = str(rt.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/")
    unloaded = []
    try:
        ps_payload = lm._http_json(f"{ollama_host}/api/ps", timeout=1)
        ps_models = ps_payload.get("models") if isinstance(ps_payload, dict) else None
        if not isinstance(ps_models, list):
            ps_models = []
    except lm._HTTP_ERRORS:
        ps_models = []
    for m in ps_models:
        if not isinstance(m, dict):
            continue
        name = m.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        name = name.strip()
        try:
            lm._http_json(
                f"{ollama_host}/api/generate",
                payload={"model": name, "keep_alive": 0},
                timeout=10,
            )
            unloaded.append(name)
        except lm._HTTP_ERRORS:
            pass
    if lm._engine_kind(manifest) == "basalt":
        api_host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
        basalt_ok, basalt_h = lm._is_basalt_loaded(api_host)
        if not (basalt_ok or isinstance(basalt_h, dict)):
            try:
                lm._http_json(f"{api_host}/v1/models", timeout=2)
                strata_exe = lm.shutil.which("strata")
                if strata_exe:
                    profile = str(rt.get("strata_profile") or "qwen4-local")
                    res = lm.subprocess.run(
                        [strata_exe, "runtime", "stop", "--profile", profile],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=30,
                    )
                    if res.returncode == 0:
                        unloaded.append(f"strata:{profile}")
            except lm._HTTP_ERRORS + (subprocess.TimeoutExpired,):
                pass
    return unloaded


def _check_cold_memory_budget(
    manifest: dict, evicted: bool = False, reclaim_grace: bool = False
) -> tuple:
    lm = runtime.local_mode_mod()
    rt = manifest.get("runtime") or {}
    min_vram = int(rt.get("min_free_vram_mib", 13500))
    min_ram = int(rt.get("min_free_ram_mib", 12288))
    wait = evicted or reclaim_grace
    deadline = lm.time.monotonic() + (2.0 if wait else 0.0)
    while True:
        vram = lm.query_gpu_vram_mib()
        ram = lm.query_system_memory_mib()
        vram_ok = bool(vram) and vram["free_vram_mib"] >= min_vram
        ram_ok = ram["free_ram_mib"] >= min_ram
        if (vram_ok and ram_ok) or lm.time.monotonic() >= deadline:
            if not vram:
                return (
                    False,
                    "Cold preflight failed: nvidia-smi not found or GPU unreadable",
                )
            if not vram_ok:
                return (
                    False,
                    f"Cold preflight failed: free VRAM {vram['free_vram_mib']} MiB < {min_vram} MiB",
                )
            if not ram_ok:
                return (
                    False,
                    f"Cold preflight failed: free RAM {ram['free_ram_mib']} MiB < {min_ram} MiB (would risk SSD swap)",
                )
            return True, ""
        lm.time.sleep(0.25)


def _find_basalt_binary(base_dir: Path, name: str):
    lm = runtime.local_mode_mod()
    for direct in (base_dir / "bin" / name, base_dir / name):
        if direct.is_file() and lm.os.access(direct, lm.os.X_OK):
            return direct
    hits = []
    for root, dirs, files in lm.os.walk(base_dir):
        dirs[:] = [
            d for d in dirs if d not in (".venv", "models", "__pycache__", ".git")
        ]
        if name in files:
            cand = Path(root) / name
            if cand.is_file() and lm.os.access(cand, lm.os.X_OK):
                hits.append(cand)
    hits.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return hits[0] if hits else None


def _resolve_basalt_paths() -> tuple:
    lm = runtime.local_mode_mod()
    env_bin = lm.os.environ.get("BASALT_BIN", "").strip()
    env_cfg = lm.os.environ.get("BASALT_CONFIG", "").strip()
    local_app = lm.os.environ.get("LOCALAPPDATA", "").strip()
    base_dir = (
        Path(local_app) / "Basalt"
        if (lm.sys.platform == "win32" and local_app)
        else (get_home_dir() / ".local" / "share" / "basalt")
    )
    name = "basalt.exe" if lm.sys.platform == "win32" else "basalt"
    exe = None
    if env_bin:
        cand = Path(os.path.expandvars(env_bin)).expanduser()
        resolved = cand.resolve()
        if resolved.is_file():
            exe = resolved
        else:
            found_bin = lm.shutil.which(str(cand))
            if found_bin:
                exe = Path(found_bin).resolve()
    else:
        found = lm.shutil.which(name) or lm.shutil.which("basalt")
        if found:
            exe = Path(found).resolve()
        elif base_dir.is_dir():
            exe = _find_basalt_binary(base_dir, name)
    cfg_raw = (
        Path(os.path.expandvars(env_cfg)).expanduser()
        if env_cfg
        else base_dir / "basalt_config.json"
    )
    cfg_abs = Path(os.path.abspath(str(cfg_raw)))
    cfg = (cfg_abs.parent.resolve() / cfg_abs.name) if cfg_abs.name else cfg_abs
    return exe, cfg


def _basalt_env() -> dict:
    lm = runtime.local_mode_mod()
    env = lm.os.environ.copy()
    if lm.sys.platform == "win32":
        local_app = lm.os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            cuda13 = (
                Path(local_app) / "Programs" / "Ollama" / "lib" / "ollama" / "cuda_v13"
            )
            if cuda13.is_dir():
                env["PATH"] = f"{cuda13}{lm.os.pathsep}{env.get('PATH', '')}"
    return env


def _terminate_process(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass
    except OSError:
        pass


def _wait_basalt_loaded(host: str, timeout_s: float, proc=None) -> tuple:
    lm = runtime.local_mode_mod()
    deadline = lm.time.monotonic() + timeout_s
    t_start = lm.time.monotonic()
    while lm.time.monotonic() < deadline:
        if proc is not None:
            rc = proc.poll()
            if rc is not None:
                return False, f"basalt serve exited early with code {rc}"
        loaded, h = lm._is_basalt_loaded(host)
        if loaded:
            return True, h
        elapsed = lm.time.monotonic() - t_start
        lm.time.sleep(0.25 if elapsed < 4.0 else (0.5 if elapsed < 20.0 else 1.0))
    return False, f"Timed out waiting for Basalt /health loaded=true at {host}"


def _ensure_basalt_server(
    manifest: dict,
    timeout_s: float = 120.0,
    skip_preflight: bool = False,
    reclaim_grace: bool = False,
) -> tuple:
    lm = runtime.local_mode_mod()
    host = str(
        (manifest.get("runtime") or {}).get("api_host") or "http://127.0.0.1:8080"
    ).rstrip("/")
    loaded, h = lm._is_basalt_loaded(host)
    if loaded:
        return True, h
    evicted_list = lm._evict_conflicting_vram(manifest)
    evicted = bool(evicted_list)
    if not skip_preflight:
        mem_ok, mem_err = lm._check_cold_memory_budget(
            manifest, evicted=evicted, reclaim_grace=reclaim_grace
        )
        if not mem_ok:
            return False, mem_err
    if evicted_list:
        loaded, h = lm._is_basalt_loaded(host)
        if loaded:
            return True, h
    if isinstance(h, dict):
        wire_id = str(
            (manifest.get("worker") or {}).get("base_model") or "qwen4-35b-a3b"
        )
        try:
            lm._http_json(f"{host}/v1/load", payload={"model": wire_id}, timeout=30)
            return lm._wait_basalt_loaded(host, timeout_s)
        except Exception as exc:
            return False, f"failed to load Basalt model via {host}/v1/load: {exc}"
    exe, cfg = lm._resolve_basalt_paths()
    if not exe or not exe.is_file():
        return (
            False,
            "basalt executable not found (set BASALT_BIN or install under LocalAppData/Basalt)",
        )
    if not cfg.is_file():
        return False, f"Basalt config not found: {cfg}"
    popen_kw = lm._detached_kwargs(lm._basalt_env())
    if cfg.parent.is_dir():
        popen_kw["cwd"] = str(cfg.parent)
    try:
        proc = lm.subprocess.Popen(
            [str(exe), "serve", "--config", str(cfg)], **popen_kw
        )
    except OSError as exc:
        return False, f"failed to start Basalt server: {exc}"
    try:
        ok, result = lm._wait_basalt_loaded(host, timeout_s, proc=proc)
    except BaseException:
        _terminate_process(proc)
        raise
    if not ok:
        _terminate_process(proc)
    return ok, result


def _ensure_ollama_server(manifest: dict, timeout_s: float = 10.0) -> tuple:
    lm = runtime.local_mode_mod()
    host = str(
        (manifest.get("runtime") or {}).get("ollama_host") or "http://127.0.0.1:11434"
    ).rstrip("/")
    try:
        return True, lm._http_json(f"{host}/api/tags", timeout=3)
    except lm._HTTP_ERRORS:
        pass
    parsed = urllib.parse.urlparse(host)
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return False, f"Ollama unreachable at {host}"
    exe = lm.shutil.which("ollama")
    if not exe:
        return False, "ollama executable not found in PATH"
    try:
        proc = lm.subprocess.Popen(
            [exe, "serve"], **lm._detached_kwargs(lm.build_ollama_env(manifest))
        )
    except OSError as exc:
        return False, f"failed to start Ollama server: {exc}"
    try:
        deadline = lm.time.monotonic() + timeout_s
        while lm.time.monotonic() < deadline:
            if proc.poll() is not None:
                return (
                    False,
                    f"Ollama server exited prematurely with code {proc.returncode}",
                )
            try:
                return True, lm._http_json(f"{host}/api/tags", timeout=2)
            except lm._HTTP_ERRORS:
                lm.time.sleep(0.25)
    except BaseException:
        _terminate_process(proc)
        raise
    _terminate_process(proc)
    return False, f"Timed out waiting for Ollama at {host}"


def _ensure_strata_server(
    manifest: dict, skip_preflight: bool = False, reclaim_grace: bool = False
) -> tuple:
    lm = runtime.local_mode_mod()
    rt = manifest.get("runtime") or {}
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    basalt_ok, basalt_h = lm._is_basalt_loaded(host)
    if basalt_ok or isinstance(basalt_h, dict):
        return (
            False,
            f"Basalt is already serving on {host}; stop Basalt before starting Strata",
        )
    try:
        return True, lm._http_json(f"{host}/v1/models", timeout=3)
    except lm._HTTP_ERRORS:
        pass
    evicted = bool(lm._evict_conflicting_vram(manifest))
    if not skip_preflight:
        mem_ok, mem_err = lm._check_cold_memory_budget(
            manifest, evicted=evicted, reclaim_grace=reclaim_grace
        )
        if not mem_ok:
            return False, mem_err
    exe = lm.shutil.which("strata")
    if not exe:
        return False, "strata executable not found in PATH"
    profile = str(rt.get("strata_profile") or "qwen4-local")
    try:
        res = lm.subprocess.run(
            [exe, "runtime", "start", "--profile", profile], timeout=120
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"strata runtime start failed for profile {profile}: {exc}"
    if res.returncode != 0:
        return False, f"strata runtime start failed for profile {profile}"
    try:
        return True, lm._http_json(f"{host}/v1/models", timeout=10)
    except lm._HTTP_ERRORS as exc:
        return False, f"strata server unreachable after start at {host}: {exc}"


def _ensure_local_server(
    manifest: dict, skip_preflight: bool = False, reclaim_grace: bool = False
) -> tuple:
    lm = runtime.local_mode_mod()
    engine = lm._engine_kind(manifest)
    if engine == "basalt":
        return lm._ensure_basalt_server(
            manifest, skip_preflight=skip_preflight, reclaim_grace=reclaim_grace
        )
    if engine == "strata":
        return lm._ensure_strata_server(
            manifest, skip_preflight=skip_preflight, reclaim_grace=reclaim_grace
        )
    return lm._ensure_ollama_server(manifest)


def _api_host_responding(host: str) -> bool:
    lm = runtime.local_mode_mod()
    try:
        lm._http_json(f"{host}/v1/models", timeout=1)
        return True
    except lm._HTTP_ERRORS:
        return False


def _wait_api_host_stopped(host: str, timeout_s: float = 5.0) -> bool:
    lm = runtime.local_mode_mod()
    deadline = lm.time.monotonic() + timeout_s
    while _api_host_responding(host):
        if lm.time.monotonic() >= deadline:
            return False
        lm.time.sleep(0.2)
    return True


def _stop_local_servers(manifest: dict) -> int:
    lm = runtime.local_mode_mod()
    unloaded = lm._evict_conflicting_vram(manifest)
    rt = manifest.get("runtime") or {}
    strata_exe = lm.shutil.which("strata")
    profile = str(rt.get("strata_profile") or "qwen4-local")
    if strata_exe and f"strata:{profile}" not in unloaded:
        try:
            lm.subprocess.run(
                [strata_exe, "runtime", "stop", "--profile", profile],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    if lm.sys.platform == "win32":
        try:
            lm.subprocess.run(
                ["taskkill", "/F", "/IM", "basalt.exe"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        pkill = lm.shutil.which("pkill")
        if pkill:
            try:
                lm.subprocess.run(
                    [pkill, "-f", "basalt serve"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    stopped = _wait_api_host_stopped(host)
    if not stopped and lm.sys.platform != "win32":
        pkill = lm.shutil.which("pkill")
        if pkill:
            try:
                lm.subprocess.run(
                    [pkill, "-9", "-f", "basalt serve"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
    print(f"[OK] Stopped local inference servers (unloaded ollama={unloaded})")
    return 0
