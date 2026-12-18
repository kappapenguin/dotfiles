"""Module registry, saved state, selection, and apply orchestration."""

import json
import re
import sys

from . import runtime
from .bytesio import write_utf8_no_bom
from .jsonc import strict_json_loads
from .links import link_points_to
from .paths import get_nvim_link_path
from .targets import sync_dotagents
from .validate_global import validate_global_dotagents


def make_dir_link_module(
    name: str, desc: str, source_rel: str, link_resolver, env_hint: str
):
    def _sync(home, check_only: bool, _skip_claude: bool):
        link_path = link_resolver(home)
        if link_path is None:
            return False, [
                (
                    f"{name} config",
                    env_hint,
                    "[ERROR]",
                    f"Target directory environment variable missing ({env_hint})",
                )
            ]
        row = runtime.core().sync_link(
            f"{name} config",
            link_path,
            runtime.repo_root() / source_rel,
            check_only,
        )
        return (row[2] != "[ERROR]"), [row]

    def _validate(home, assert_true, _saved_opts: dict = None):
        link_path = link_resolver(home)
        src = runtime.repo_root() / source_rel
        ok = link_points_to(link_path, src)
        assert_true(ok, f"{link_path} link/junction points to {source_rel}")

    return {"name": name, "desc": desc, "sync": _sync, "validate": _validate}


MODULES = [
    {
        "name": "dotagents",
        "desc": "Agent rules, skills, generated mode, and editor defaults",
        "sync": sync_dotagents,
        "validate": validate_global_dotagents,
    },
    make_dir_link_module(
        "nvim",
        "Neovim (LazyVim) configuration",
        "nvim",
        get_nvim_link_path,
        "%LOCALAPPDATA%\\nvim",
    ),
]
MODULE_MAP = {m["name"]: m for m in MODULES}


def resolve_modules(raw_tokens: list) -> list:
    module_map = runtime.module_map()
    valid_map = {name.lower(): name for name in module_map}
    resolved = []
    for raw in raw_tokens:
        for tok in (p.strip() for p in str(raw).split(",") if p.strip()):
            canon = valid_map.get(tok.lower())
            if canon is None:
                raise ValueError(
                    f"Unknown module '{tok}'. Valid modules: {', '.join(module_map)}"
                )
            if canon not in resolved:
                resolved.append(canon)
    return resolved


def read_saved_state():
    default_opts = {"skip_claude": False, "skip_hook": False}
    state_path = runtime.state_file()
    if not state_path.is_file():
        return False, [], dict(default_opts)
    try:
        data = strict_json_loads(runtime.core().read_utf8(state_path))
        if not isinstance(data, dict) or "modules" not in data:
            return False, [], dict(default_opts)
        raw = data["modules"]
        if not isinstance(raw, list):
            return False, [], dict(default_opts)
        mods = []
        for item in raw:
            for tok in (p.strip() for p in str(item).split(",") if p.strip()):
                try:
                    for canon in resolve_modules([tok]):
                        if canon not in mods:
                            mods.append(canon)
                except ValueError:
                    print(
                        f"[WARN] Ignoring unknown saved module '{tok}' in {state_path}",
                        file=sys.stderr,
                    )
        opts = {}
        for key in ("skip_claude", "skip_hook"):
            val = data.get(key, False)
            if isinstance(val, bool):
                opts[key] = val
            else:
                print(
                    f"[WARN] Ignoring non-boolean saved option '{key}' in {state_path}",
                    file=sys.stderr,
                )
                opts[key] = False
        return (len(mods) > 0), mods, opts
    except Exception as exc:
        print(f"[WARN] Could not read {state_path}: {exc}", file=sys.stderr)
        return False, [], dict(default_opts)


def write_saved_state(modules: list, skip_claude: bool, skip_hook: bool):
    state_path = runtime.state_file()
    existing = {}
    if state_path.is_file():
        try:
            loaded = strict_json_loads(runtime.core().read_utf8(state_path))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}
    unknown = sorted(
        k for k in existing if k not in ("modules", "skip_claude", "skip_hook")
    )
    if unknown:
        print(
            f"[WARN] Preserving unknown key(s) in {state_path}: {', '.join(unknown)}",
            file=sys.stderr,
        )
    ordered = [m["name"] for m in runtime.modules() if m["name"] in modules]
    payload = dict(existing)
    payload["modules"] = ordered
    for key, value in (("skip_claude", skip_claude), ("skip_hook", skip_hook)):
        if value:
            payload[key] = True
        else:
            payload.pop(key, None)
    write_utf8_no_bom(
        state_path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    )


def select_modules_interactive(initial: list):
    modules_list = runtime.modules()
    module_map = runtime.module_map()
    selected, had_input = set(initial), False
    while True:
        print(f"\nDotfiles setup ({runtime.repo_root()})")
        for idx, mod in enumerate(modules_list, start=1):
            mark = "[x]" if mod["name"] in selected else "[ ]"
            print(f"  [{idx}] {mark} {mod['name']:<12} - {mod['desc']}")
        sys.stdout.write(
            f"Select modules (1-{len(modules_list)} to toggle, 'a'=all, 'n'=none, 'q'=quit, Enter=apply): "
        )
        sys.stdout.flush()
        line = sys.stdin.readline()
        if line == "":
            print()
            if had_input and selected:
                break
            if had_input:
                print("No modules selected at EOF; cancelled.")
                return "cancel", []
            print(
                "Interactive input ended immediately (EOF). Use --all or module names.",
                file=sys.stderr,
            )
            return "error", []
        had_input = True
        trimmed = line.strip()
        if not trimmed:
            if selected:
                break
            print("At least one module must be selected (or enter 'q' to cancel).")
            continue
        low = trimmed.lower()
        if low in ("q", "quit"):
            print("Cancelled.")
            return "cancel", []
        if low in ("a", "all"):
            selected = set(module_map)
            continue
        if low in ("n", "none"):
            selected.clear()
            continue
        for tok in re.split(r"[\s,]+", trimmed):
            if tok.isdigit() and 1 <= int(tok) <= len(modules_list):
                name = modules_list[int(tok) - 1]["name"]
                selected.symmetric_difference_update({name})
            elif tok:
                print(
                    f"Invalid selection '{tok}'. Enter 1-{len(modules_list)}, 'a', 'n', 'q', or Enter."
                )
    return "apply", [m["name"] for m in modules_list if m["name"] in selected]


def _resolve_selection(opts: dict, found_saved: bool, saved: list, explicit):
    state_path = runtime.state_file()
    if opts["sync_saved"]:
        if not found_saved:
            if state_path.is_file():
                print(
                    f"Saved state file {state_path} is invalid or contains no valid modules. Run ./setup to reconfigure.",
                    file=sys.stderr,
                )
                return None, 1
            return None, 0
        return saved, None
    if explicit is not None:
        return explicit, None
    if opts["check"]:
        if (not found_saved) and state_path.is_file():
            print(
                f"Saved state file {state_path} is invalid or contains no valid modules. Run ./setup to reconfigure.",
                file=sys.stderr,
            )
            return None, 1
        return (saved if found_saved else list(runtime.module_map())), None
    action, selected = select_modules_interactive(
        saved if found_saved else list(runtime.module_map())
    )
    if action != "apply":
        return None, (0 if action == "cancel" else 1)
    return selected, None


def _selection_to_save(
    opts: dict,
    saved: list,
    selected_modules: list,
    succeeded_modules: list,
    all_ok: bool,
    is_full_selection: bool,
    is_explicit_subset: bool,
):
    if opts["sync_saved"]:
        if (
            opts["skip_claude"]
            or opts["no_skip_claude"]
            or opts["skip_hook"]
            or opts["no_skip_hook"]
        ):
            return saved
        return None
    if is_full_selection:
        return (
            selected_modules
            if all_ok
            else [
                m["name"]
                for m in runtime.modules()
                if m["name"] in (set(saved) | set(succeeded_modules))
            ]
        )
    if is_explicit_subset:
        return [
            m["name"]
            for m in runtime.modules()
            if m["name"] in (set(saved) | set(succeeded_modules))
        ]
    return None


def _sync_git_hooks_path(
    opts: dict, effective_skip_hook: bool, succeeded_modules: list
):
    run_git = runtime.core()._run_git
    if not effective_skip_hook and succeeded_modules:
        hp = run_git(
            ["config", "--local", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
        )
        if hp is not None and hp.stdout.strip() != ".githooks":
            res = run_git(["config", "--local", "core.hooksPath", ".githooks"])
            if res is None or res.returncode != 0:
                print(
                    "[WARN] Failed to configure git core.hooksPath = .githooks",
                    file=sys.stderr,
                )
    elif opts["skip_hook"]:
        hp = run_git(
            ["config", "--local", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
        )
        if hp is not None and hp.returncode == 0 and hp.stdout.strip() == ".githooks":
            res = run_git(["config", "--local", "--unset", "core.hooksPath"])
            if res is None or res.returncode != 0:
                print("[WARN] Failed to unset git core.hooksPath", file=sys.stderr)


def _apply_modules(
    selected_modules: list,
    home,
    check_only: bool,
    effective_skip_claude: bool,
):
    module_map = runtime.module_map()
    all_rows, all_ok, succeeded_modules = [], True, []
    for mod in selected_modules:
        ok, rows = module_map[mod]["sync"](home, check_only, effective_skip_claude)
        all_rows.extend(rows)
        all_ok = all_ok and ok
        if ok:
            succeeded_modules.append(mod)
    return all_rows, all_ok, succeeded_modules


def _finalize_apply(
    opts: dict,
    saved: list,
    selected_modules: list,
    succeeded_modules: list,
    all_ok: bool,
    is_full_selection: bool,
    is_explicit_subset: bool,
    effective_skip_claude: bool,
    effective_skip_hook: bool,
):
    if succeeded_modules:
        to_save = _selection_to_save(
            opts,
            saved,
            selected_modules,
            succeeded_modules,
            all_ok,
            is_full_selection,
            is_explicit_subset,
        )
        if to_save is not None:
            try:
                write_saved_state(to_save, effective_skip_claude, effective_skip_hook)
            except OSError as exc:
                print(
                    f"[ERROR] Failed to write {runtime.state_file()}: {exc}",
                    file=sys.stderr,
                )
                all_ok = False
    _sync_git_hooks_path(opts, effective_skip_hook, succeeded_modules)
    return all_ok


def _effective_skip_flag(cli_skip: bool, cli_no_skip: bool, saved: bool) -> bool:
    if cli_skip:
        return True
    if cli_no_skip:
        return False
    return saved
