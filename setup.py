#!/usr/bin/env python3
"""Single-file cross-platform dotfiles setup, sync, update, and validation CLI."""

import copy
import datetime
import errno
import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

IS_WINDOWS = sys.platform == "win32"
REPO_ROOT = Path(__file__).resolve().parent
STATE_FILE = REPO_ROOT / ".dotfiles-state.json"

MODULES = [
    ("dotagents", "Agent rules, skills, hooks, and OpenCode defaults"),
    ("nvim", "Neovim (LazyVim) configuration"),
]

VALID_TRIGGERS = {"always_on", "glob", "model_decision", "manual"}
EXEC_TARGETS = ("setup", "setup.py", ".githooks/post-merge", ".githooks/post-rewrite")


def show_help():
    lines = [
        "setup - cross-platform dotfiles setup, update, and validation",
        "",
        "Usage:",
        "  ./setup                          Interactive module selection and apply",
        "  ./setup --all                    Apply all modules without prompt (-a)",
        "  ./setup nvim                     Apply specific module(s) by name",
        "  ./setup dotagents nvim           Apply multiple modules",
        "  ./setup --modules dotagents,nvim Apply comma-separated modules (-m)",
        "  ./setup --check                  Check status without making changes",
        "  ./setup --update                 git pull --ff-only and sync saved modules (-u)",
        "  ./setup --validate               Run validation checks (add --skip-global for local only)",
        "  ./setup --skip-hook              Do not configure git core.hooksPath",
        "  ./setup --skip-claude            Skip ~/.claude/skills link (dotagents)",
        "  ./setup --help                   Show this help (-h)",
        "",
        "Available modules:",
    ]
    for name, desc in MODULES:
        lines.append(f"  - {name:<12} {desc}")
    print("\n".join(lines))


# --- Platform path helpers ---

def get_home_dir() -> Path:
    if IS_WINDOWS:
        val = os.environ.get("USERPROFILE", "").strip()
        if val:
            return Path(val)
    else:
        val = os.environ.get("HOME", "").strip()
        if val:
            return Path(val)
    return Path.home()


def get_xdg_config_dir(home: Path) -> Path:
    val = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(val) if val else (home / ".config")


def get_nvim_link_path(home: Path):
    if IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "").strip()
        return (Path(local) / "nvim") if local else None
    return get_xdg_config_dir(home) / "nvim"


def get_opencode_config_path(home: Path) -> Path:
    if IS_WINDOWS:
        return home / ".config" / "opencode" / "opencode.jsonc"
    return get_xdg_config_dir(home) / "opencode" / "opencode.jsonc"


def to_slash(path) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def strip_win_prefix(s: str) -> str:
    if s.startswith("\\\\?\\UNC\\"):
        return "\\\\" + s[8:]
    if s.startswith("\\\\?\\"):
        return s[4:]
    return s


def normalize_path(path) -> str:
    s = strip_win_prefix(str(path))
    if IS_WINDOWS:
        return os.path.normcase(os.path.normpath(os.path.abspath(s)))
    return os.path.realpath(s)


# --- Encoding & JSONC helpers ---

def has_bom(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(3) == b"\xef\xbb\xbf"
    except OSError:
        return False


def read_utf8_text(path: Path) -> str:
    with open(path, "r", encoding="utf-8-sig") as f:
        return f.read()


def write_utf8_no_bom(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def remove_jsonc_extras(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        return ""
    comment_re = re.compile(r'("(?:\\.|[^"\\])*")|(?://[^\r\n]*|/\*.*?\*/)', re.DOTALL)
    no_comments = comment_re.sub(lambda m: m.group(1) if m.group(1) is not None else "", text)
    comma_re = re.compile(r'("(?:\\.|[^"\\])*")|,(\s*[}\]])', re.DOTALL)
    return comma_re.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(2), no_comments)


def get_json_state(path: Path) -> dict:
    state = {"exists": False, "has_bom": False, "obj": None, "error": ""}
    if not path.is_file():
        return state
    state["exists"] = True
    try:
        raw = path.read_bytes()
        state["has_bom"] = raw.startswith(b"\xef\xbb\xbf")
        cleaned = remove_jsonc_extras(raw.decode("utf-8-sig"))
        if not cleaned.strip():
            state["obj"] = {}
        else:
            parsed = json.loads(cleaned)
            if parsed is None:
                parsed = {}
            if not isinstance(parsed, dict):
                state["error"] = "Top-level JSON value must be an object"
            else:
                state["obj"] = parsed
    except Exception as exc:
        state["error"] = str(exc)
    return state


def sync_json_object(
    component: str,
    path: Path,
    desired_obj: dict,
    state: dict,
    check_only: bool,
    ok_detail: str = "Content matches",
    create_detail: str = "Written (UTF-8, no BOM)",
    update_detail: str = "Written (UTF-8, no BOM)",
):
    if state["error"]:
        return (component, str(path), "[ERROR]", f"Cannot parse existing JSON: {state['error']}")
    exists = state["exists"]
    if exists:
        if (not state["has_bom"]) and (state["obj"] == desired_obj):
            return (component, str(path), "[OK]", ok_detail)
        if check_only:
            detail = "Unexpected BOM" if state["has_bom"] else "Content differs"
            return (component, str(path), "[PENDING]", detail)
    elif check_only:
        return (component, str(path), "[PENDING]", "File missing")

    detail = update_detail if exists else create_detail
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if exists:
            shutil.copyfile(path, str(path) + ".bak")
        text = json.dumps(desired_obj, indent=2, ensure_ascii=False) + "\n"
        json.loads(text)
        write_utf8_no_bom(path, text)
        return (component, str(path), "[UPDATED]", detail)
    except Exception as exc:
        return (component, str(path), "[ERROR]", f"Failed to write JSON: {exc}")


# --- Cross-platform link / junction helpers ---

def is_link_or_junction(path: Path) -> bool:
    if os.path.islink(path):
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if is_junc is not None:
        try:
            if is_junc(path):
                return True
        except OSError:
            pass
    try:
        st = os.lstat(path)
        if IS_WINDOWS:
            attrs = getattr(st, "st_file_attributes", 0)
            if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                return True
    except OSError:
        return False
    return False


def get_link_target_normalized(path: Path) -> str:
    try:
        raw = os.readlink(path)
    except OSError:
        return ""
    raw = strip_win_prefix(raw)
    if not os.path.isabs(raw):
        raw = os.path.join(str(path.parent), raw)
    return normalize_path(raw)


def create_dir_link(target: Path, link_path: Path):
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if IS_WINDOWS:
        import _winapi
        _winapi.CreateJunction(str(target), str(link_path))
    else:
        os.symlink(str(target), str(link_path))


def remove_link(link_path: Path):
    if IS_WINDOWS:
        try:
            os.rmdir(link_path)
        except OSError:
            os.unlink(link_path)
    else:
        os.unlink(link_path)


def backup_real_path(link_path: Path) -> Path:
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = Path(f"{link_path}.bak.{stamp}")
    suffix = 1
    while os.path.lexists(bak):
        bak = Path(f"{link_path}.bak.{stamp}-{suffix}")
        suffix += 1
    try:
        os.rename(link_path, bak)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            shutil.move(str(link_path), str(bak))
        else:
            raise
    return bak


def sync_link(component: str, link_path: Path, target_path: Path, check_only: bool, backup_existing: bool = True):
    link_kind = "Junction" if IS_WINDOWS else "Symlink"
    if not target_path.is_dir():
        return (component, str(link_path), "[ERROR]", f"Source missing: {target_path}")
    expected = normalize_path(target_path)

    if not os.path.lexists(link_path):
        if check_only:
            return (component, str(link_path), "[PENDING]", f"{link_kind} missing")
        try:
            create_dir_link(target_path, link_path)
            return (component, str(link_path), "[UPDATED]", f"{link_kind} -> {target_path}")
        except OSError as exc:
            return (component, str(link_path), "[ERROR]", f"Failed to create {link_kind.lower()}: {exc}")

    if not is_link_or_junction(link_path):
        if not backup_existing:
            return (component, str(link_path), "[ERROR]", "Real directory/file exists; refusing to delete")
        if check_only:
            return (component, str(link_path), "[PENDING]", "Real directory/file exists; will back up to *.bak.<timestamp> and link")
        try:
            bak_path = backup_real_path(link_path)
            create_dir_link(target_path, link_path)
            return (component, str(link_path), "[UPDATED]", f"Backed up to {bak_path}; {link_kind} -> {target_path}")
        except OSError as exc:
            return (component, str(link_path), "[ERROR]", f"Failed to back up and create {link_kind.lower()} (close any open terminal/editor using it): {exc}")

    current = get_link_target_normalized(link_path)
    if current and current == expected:
        return (component, str(link_path), "[OK]", f"{link_kind} points to target")
    if check_only:
        detail = f"{link_kind} points elsewhere: {current}" if current else f"{link_kind} points elsewhere"
        return (component, str(link_path), "[PENDING]", detail)
    try:
        remove_link(link_path)
        create_dir_link(target_path, link_path)
        return (component, str(link_path), "[UPDATED]", f"{link_kind} -> {target_path}")
    except OSError as exc:
        return (component, str(link_path), "[ERROR]", f"Failed to replace {link_kind.lower()}: {exc}")


# --- Table formatting ---

def print_table(title: str, rows: list):
    print(f"\n{title}\n")
    w_c = max([len("Component")] + [len(r[0]) for r in rows])
    w_t = max([len("Target")] + [len(r[1]) for r in rows])
    w_s = max([len("Status")] + [len(r[2]) for r in rows])
    print(f"{'Component':<{w_c}}  {'Target':<{w_t}}  {'Status':<{w_s}}  Detail")
    print(f"{'-' * w_c}  {'-' * w_t}  {'-' * w_s}  ------")
    for comp, target, status, detail in rows:
        print(f"{comp:<{w_c}}  {target:<{w_t}}  {status:<{w_s}}  {detail}")
    print()


# --- Module sync handlers ---

def sync_dotagents(home: Path, check_only: bool, skip_claude: bool):
    dot_root = REPO_ROOT / "dotagents"
    dot_slash = to_slash(dot_root)
    rows = []

    if shutil.which("node") is None:
        print("[WARN] 'node' command not found in PATH; Antigravity SessionStart hook requires Node.js at runtime.", file=sys.stderr)

    # 1. Antigravity global manifests and SessionStart hook
    gemini_dir = home / ".gemini" / "config"
    skills_desired = {"entries": [{"path": f"{dot_slash}/.agents/skills"}]}
    rules_desired = {
        "entries": [
            {"path": f"{dot_slash}/.agents/rules/common"},
            {"path": f"{dot_slash}/.agents/rules/commander"},
        ]
    }
    skills_json = gemini_dir / "skills.json"
    rules_json = gemini_dir / "rules.json"
    hooks_json = gemini_dir / "hooks.json"

    rows.append(sync_json_object("Antigravity skills.json", skills_json, skills_desired, get_json_state(skills_json), check_only))
    rows.append(sync_json_object("Antigravity rules.json", rules_json, rules_desired, get_json_state(rules_json), check_only))

    hooks_state = get_json_state(hooks_json)
    if hooks_state["error"]:
        rows.append(sync_json_object("Antigravity hooks.json", hooks_json, {}, hooks_state, check_only))
    else:
        hooks_desired = copy.deepcopy(hooks_state["obj"]) if hooks_state["obj"] is not None else {}
        hooks_desired.pop("agentcontrol-session-start", None)
        hooks_desired["dotagents-session-start"] = {
            "SessionStart": [
                {
                    "type": "command",
                    "command": f'node "{dot_slash}/.agents/hooks/session-start.mjs"',
                    "timeout": 5,
                }
            ]
        }
        rows.append(sync_json_object(
            "Antigravity hooks.json",
            hooks_json,
            hooks_desired,
            hooks_state,
            check_only,
            ok_detail="SessionStart hook already current",
            create_detail="Created with SessionStart hook",
            update_detail="Upserted SessionStart hook (backup written)",
        ))

    # 2. Cross-editor skill links
    skills_target = dot_root / ".agents" / "skills"
    rows.append(sync_link("Generic agents skill link", home / ".agents" / "skills", skills_target, check_only, backup_existing=True))
    if not skip_claude:
        rows.append(sync_link("Claude skill link", home / ".claude" / "skills", skills_target, check_only, backup_existing=True))

    # 3. OpenCode global opencode.jsonc defaults and rules/common instructions
    common_rules_dir = dot_root / ".agents" / "rules" / "common"
    common_rule_paths = []
    if common_rules_dir.is_dir():
        for entry in sorted(common_rules_dir.iterdir(), key=lambda p: p.name):
            if entry.is_file() and entry.suffix == ".md":
                common_rule_paths.append(to_slash(entry))

    opencode_path = get_opencode_config_path(home)
    defaults_path = dot_root / ".agents" / "opencode.defaults.json"
    defaults = None
    defaults_error = ""
    if not defaults_path.is_file():
        defaults_error = "File missing"
    else:
        try:
            defaults = json.loads(read_utf8_text(defaults_path))
            if not isinstance(defaults, dict):
                defaults_error = "Empty or non-object JSON document"
        except Exception as exc:
            defaults_error = f"Invalid JSON: {exc}"

    if defaults_error:
        rows.append(("OpenCode defaults", str(defaults_path), "[ERROR]", defaults_error))
    else:
        oc_state = get_json_state(opencode_path)
        if oc_state["error"]:
            rows.append(("OpenCode instructions", str(opencode_path), "[ERROR]", f"Cannot parse existing JSONC: {oc_state['error']}"))
        else:
            oc_desired = (
                copy.deepcopy(oc_state["obj"])
                if oc_state["obj"] is not None
                else {"$schema": "https://opencode.ai/config.json"}
            )
            try:
                rules_prefix = f"{dot_slash}/.agents/rules/"
                instructions = []
                seen_norm = set()
                existing_instructions = oc_desired.get("instructions")
                if isinstance(existing_instructions, list):
                    for entry in existing_instructions:
                        if entry is None:
                            continue
                        entry_text = str(entry)
                        norm = entry_text.replace("\\", "/")
                        if norm.lower().startswith(rules_prefix.lower()):
                            continue
                        if not re.match(r"^https?://", norm):
                            if re.search(r"(?:^|/)\.agents/rules/(?:common|commander)/[^/]+\.md$", norm):
                                resolved = Path(home / entry_text[2:]) if (entry_text.startswith("~/") or entry_text.startswith("~\\")) else Path(entry_text)
                                if not resolved.is_file():
                                    continue
                        if norm not in seen_norm:
                            instructions.append(entry_text)
                            seen_norm.add(norm)
                for rule_path in common_rule_paths:
                    if rule_path not in seen_norm:
                        instructions.append(rule_path)
                        seen_norm.add(rule_path)
                oc_desired["instructions"] = instructions

                for key in ("model", "formatter", "tool_output"):
                    if key in defaults:
                        oc_desired[key] = copy.deepcopy(defaults[key])

                agents_obj = oc_desired.get("agents")
                if not isinstance(agents_obj, dict):
                    agents_obj = {}
                default_agents = defaults.get("agents")
                if isinstance(default_agents, dict):
                    for k, v in default_agents.items():
                        agents_obj[k] = copy.deepcopy(v)
                oc_desired["agents"] = agents_obj

                policies = []
                if isinstance(oc_desired.get("policies"), list):
                    for p in oc_desired["policies"]:
                        if isinstance(p, dict):
                            policies.append(p)
                if isinstance(defaults.get("policies"), list):
                    for p in defaults["policies"]:
                        if not isinstance(p, dict):
                            continue
                        sig = (str(p.get("action", "")), str(p.get("resource", "")), str(p.get("effect", "")))
                        if not any((str(m.get("action", "")), str(m.get("resource", "")), str(m.get("effect", ""))) == sig for m in policies):
                            policies.append(copy.deepcopy(p))
                oc_desired["policies"] = policies

                rows.append(sync_json_object(
                    "OpenCode instructions",
                    opencode_path,
                    oc_desired,
                    oc_state,
                    check_only,
                    ok_detail="defaults/instructions already current",
                    create_detail="Created with defaults and rules/common instructions",
                    update_detail="Updated defaults and rules/common instructions (backup written)",
                ))
            except Exception as exc:
                rows.append(("OpenCode instructions", str(opencode_path), "[ERROR]", f"Failed to build JSON: {exc}"))

    ok = all(r[2] != "[ERROR]" for r in rows)
    return ok, rows


def sync_nvim(home: Path, check_only: bool):
    link_path = get_nvim_link_path(home)
    if link_path is None:
        return False, [("nvim config", "%LOCALAPPDATA%\\nvim", "[ERROR]", "LOCALAPPDATA is not set")]
    row = sync_link("nvim config", link_path, REPO_ROOT / "nvim", check_only, backup_existing=True)
    return (row[2] != "[ERROR]"), [row]


# --- Module selection & state persistence ---

def canonical_module_names():
    return [name for name, _ in MODULES]


def resolve_modules(raw_tokens: list) -> list:
    valid = canonical_module_names()
    valid_map = {n.lower(): n for n in valid}
    resolved = []
    for raw in raw_tokens:
        for part in str(raw).split(","):
            tok = part.strip()
            if not tok:
                continue
            canon = valid_map.get(tok.lower())
            if canon is None:
                raise ValueError(f"Unknown module '{tok}'. Valid modules: {', '.join(valid)}")
            if canon not in resolved:
                resolved.append(canon)
    return resolved


def read_saved_state():
    if not STATE_FILE.is_file():
        return False, []
    try:
        data = json.loads(read_utf8_text(STATE_FILE))
        if not isinstance(data, dict) or "modules" not in data:
            return False, []
        raw = data["modules"]
        raw_list = raw if isinstance(raw, list) else [raw]
        mods = resolve_modules(raw_list)
        return (len(mods) > 0), mods
    except Exception as exc:
        print(f"[WARN] Could not read {STATE_FILE}: {exc}", file=sys.stderr)
        return False, []


def save_modules_state(selected: list):
    text = json.dumps({"modules": list(selected)}, indent=2, ensure_ascii=False) + "\n"
    write_utf8_no_bom(STATE_FILE, text)


def select_modules_interactive(initial: list):
    selected = set(initial)
    had_input = False
    while True:
        print(f"\nDotfiles setup ({REPO_ROOT})")
        for idx, (name, desc) in enumerate(MODULES, start=1):
            mark = "[x]" if name in selected else "[ ]"
            print(f"  [{idx}] {mark} {name:<12} - {desc}")
        prompt = f"Select modules (1-{len(MODULES)} to toggle, 'a'=all, 'n'=none, 'q'=quit, Enter=apply): "
        try:
            sys.stdout.write(prompt)
            sys.stdout.flush()
            line = sys.stdin.readline()
        except EOFError:
            line = ""
        if line == "":
            print()
            if had_input and selected:
                break
            if had_input:
                print("No modules selected at EOF; cancelled.")
                return "cancel", []
            print("Interactive input ended immediately (EOF). Use --all or module names.", file=sys.stderr)
            return "error", []
        had_input = True
        trimmed = line.strip()
        if trimmed == "":
            if not selected:
                print("At least one module must be selected (or enter 'q' to cancel).")
                continue
            break
        low = trimmed.lower()
        if low in ("q", "quit"):
            print("Cancelled.")
            return "cancel", []
        if low in ("a", "all"):
            selected = set(canonical_module_names())
            continue
        if low in ("n", "none"):
            selected.clear()
            continue
        for tok in re.split(r"[\s,]+", trimmed):
            if not tok:
                continue
            if tok.isdigit() and 1 <= int(tok) <= len(MODULES):
                m_name = MODULES[int(tok) - 1][0]
                if m_name in selected:
                    selected.remove(m_name)
                else:
                    selected.add(m_name)
            else:
                print(f"Invalid selection '{tok}'. Enter 1-{len(MODULES)}, 'a', 'n', 'q', or Enter.")
    ordered = [name for name, _ in MODULES if name in selected]
    return "apply", ordered


# --- Validation ---

def find_posix_bash():
    if IS_WINDOWS:
        candidates = []
        git_exe = shutil.which("git")
        if git_exe:
            git_root = Path(git_exe).resolve().parent.parent
            candidates.extend([git_root / "bin" / "bash.exe", git_root / "usr" / "bin" / "bash.exe"])
        candidates.append(Path(r"C:\Program Files\Git\bin\bash.exe"))
        for cand in candidates:
            if cand.is_file():
                return str(cand)
        path_bash = shutil.which("bash")
        if path_bash and not re.search(r"[\\/]Windows[\\/]system32[\\/]bash\.exe$", path_bash, re.IGNORECASE):
            return path_bash
        return None
    return shutil.which("bash")


def parse_frontmatter(text: str):
    m = re.match(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", text, re.DOTALL)
    return m.group(1) if m else None


def get_frontmatter_value(fm: str, key: str):
    m = re.search(rf"(?m)^{re.escape(key)}:[ \t]*(.*)$", fm)
    if not m:
        return None
    val = m.group(1).strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1]
    return val


def run_validate(skip_global: bool) -> int:
    home = get_home_dir()
    pass_count = 0
    fail_count = 0

    def assert_true(cond: bool, msg: str):
        nonlocal pass_count, fail_count
        if cond:
            print(f"[PASS] {msg}")
            pass_count += 1
        else:
            print(f"[FAIL] {msg}")
            fail_count += 1

    # Collect repository files once
    repo_files = []
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for fn in sorted(files):
            p = Path(root) / fn
            if p == STATE_FILE or re.search(r"\.bak($|\.)", fn):
                continue
            repo_files.append(p)
    repo_files.sort()

    # 1. Skills
    print("\n== Skills ==")
    dot_root = REPO_ROOT / "dotagents"
    dot_slash = to_slash(dot_root)
    skills_dir = dot_root / ".agents" / "skills"
    skill_dirs = sorted([d for d in skills_dir.iterdir() if d.is_dir()], key=lambda d: d.name) if skills_dir.is_dir() else []
    assert_true(len(skill_dirs) > 0, f"Found {len(skill_dirs)} skill directories under dotagents/.agents/skills")
    for sdir in skill_dirs:
        sname = sdir.name
        sfile = sdir / "SKILL.md"
        pfx = f"Skill '{sname}'"
        if not sfile.is_file():
            assert_true(False, f"{pfx}: SKILL.md is missing")
            continue
        assert_true(not has_bom(sfile), f"{pfx}: SKILL.md has no BOM")
        stext = read_utf8_text(sfile)
        fm = parse_frontmatter(stext)
        assert_true(fm is not None, f"{pfx}: has YAML frontmatter")
        if fm is None:
            continue
        dname = get_frontmatter_value(fm, "name")
        assert_true(bool(dname and dname.strip()), f"{pfx}: frontmatter name is set")
        if dname and dname.strip():
            assert_true(dname == sname, f"{pfx}: name matches folder")
            assert_true(bool(re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", dname)), f"{pfx}: name is kebab-case")
            assert_true(len(dname) <= 64, f"{pfx}: name <= 64 characters")
        desc = get_frontmatter_value(fm, "description")
        assert_true(bool(desc and desc.strip()), f"{pfx}: description is set")
        assert_true((not desc) or len(desc) <= 200, f"{pfx}: description <= 200 characters")
        assert_true(bool(desc and re.search(r"(?i)\b(don't|do not|never)\s+use\b", desc)), f"{pfx}: description has a negative trigger")
        assert_true(sfile.stat().st_size <= 2500, f"{pfx}: SKILL.md <= 2,500 bytes")
        assert_true(len(stext.splitlines()) <= 40, f"{pfx}: SKILL.md <= 40 lines")
        for lm in re.finditer(r"\[[^\]]*\]\(([^)]+)\)", stext):
            lt = lm.group(1).strip()
            if lt.startswith("<") and ">" in lt:
                lt = lt[1:lt.index(">")]
            lt = re.sub(r"#.*$", "", lt.split()[0] if lt.split() else "")
            if not lt or re.match(r"^(https?://|#|mailto:)", lt) or os.path.isabs(lt):
                continue
            from urllib.parse import unquote
            assert_true((sdir / unquote(lt)).exists(), f"{pfx}: link '{lt}' resolves")

    # 2. Rules
    print("\n== Rules ==")
    common_rules_dir = dot_root / ".agents" / "rules" / "common"
    commander_rules_dir = dot_root / ".agents" / "rules" / "commander"
    for rdir in (common_rules_dir, commander_rules_dir):
        rel_dir = to_slash(rdir.relative_to(REPO_ROOT))
        if not rdir.is_dir():
            assert_true(False, f"Rule directory is missing: {rel_dir}")
            continue
        is_common = (rdir == common_rules_dir)
        rfiles = sorted([p for p in rdir.iterdir() if p.is_file() and p.suffix == ".md"], key=lambda p: p.name)
        assert_true(len(rfiles) > 0, f"Found {len(rfiles)} rule files in {rel_dir}")
        for rfile in rfiles:
            rel_r = to_slash(rfile.relative_to(REPO_ROOT))
            pfx = f"Rule '{rel_r}'"
            assert_true(not has_bom(rfile), f"{pfx}: no BOM")
            rtext = read_utf8_text(rfile)
            fm = parse_frontmatter(rtext)
            assert_true(fm is not None, f"{pfx}: has YAML frontmatter")
            if fm is not None:
                trig = get_frontmatter_value(fm, "trigger")
                assert_true(trig in VALID_TRIGGERS, f"{pfx}: trigger is one of {', '.join(sorted(VALID_TRIGGERS))}")
            if is_common:
                assert_true(not re.search(r"(delegate_task|opencode-delegation|providerInstanceId)", rtext), f"{pfx}: no delegation terms in rules/common")
            assert_true(len(rtext.splitlines()) <= 25, f"{pfx}: <= 25 lines")
            assert_true(rfile.stat().st_size <= 1800, f"{pfx}: <= 1,800 bytes")

    # 3. dotagents docs
    print("\n== dotagents docs ==")
    dot_agents_md = dot_root / "AGENTS.md"
    assert_true(dot_agents_md.is_file(), "dotagents/AGENTS.md exists")
    if dot_agents_md.is_file():
        assert_true(not has_bom(dot_agents_md), "dotagents/AGENTS.md has no BOM")
        assert_true(len(read_utf8_text(dot_agents_md).splitlines()) <= 20, "dotagents/AGENTS.md <= 20 lines")
        assert_true(dot_agents_md.stat().st_size <= 1500, "dotagents/AGENTS.md <= 1,500 bytes")
    dot_readme = dot_root / "README.md"
    assert_true(dot_readme.is_file(), "dotagents/README.md exists")
    if dot_readme.is_file():
        r_text = read_utf8_text(dot_readme)
        skill_names = [d.name for d in skill_dirs]
        for sname in skill_names:
            assert_true(f"`{sname}`" in r_text, f"dotagents/README.md documents skill '{sname}'")
        for rm in re.finditer(r"(?m)^\|\s*`([a-z0-9]+(?:-[a-z0-9]+)*)`\s*\|", r_text):
            assert_true(rm.group(1) in skill_names, f"dotagents/README.md skill row '{rm.group(1)}' matches an existing skill")

    # 4. Local manifests & hooks
    print("\n== Local manifests & hooks ==")
    rules_manifest = dot_root / ".agents" / "rules.json"
    assert_true(rules_manifest.is_file(), "Local manifest exists: dotagents/.agents/rules.json")
    if rules_manifest.is_file():
        assert_true(not has_bom(rules_manifest), "dotagents/.agents/rules.json has no BOM")
        try:
            mdata = json.loads(read_utf8_text(rules_manifest))
            entries = mdata.get("entries") or []
            assert_true(len(entries) > 0, "dotagents/.agents/rules.json has entries")
            dot_norm = normalize_path(dot_root)
            for ent in entries:
                ep = str((ent or {}).get("path", ""))
                if not ep.strip():
                    assert_true(False, "dotagents/.agents/rules.json entry has a path")
                    continue
                abs_ent = Path(ep) if os.path.isabs(ep) else (dot_root / ep)
                assert_true(normalize_path(abs_ent).startswith(dot_norm), f"dotagents/.agents/rules.json entry '{ep}' is inside dotagents")
                assert_true(abs_ent.exists(), f"dotagents/.agents/rules.json entry '{ep}' exists")
        except Exception as exc:
            assert_true(False, f"dotagents/.agents/rules.json is valid JSON: {exc}")

    defaults_path = dot_root / ".agents" / "opencode.defaults.json"
    assert_true(defaults_path.is_file(), "Local defaults exist: dotagents/.agents/opencode.defaults.json")
    if defaults_path.is_file():
        assert_true(not has_bom(defaults_path), "dotagents/.agents/opencode.defaults.json has no BOM")
        try:
            ddata = json.loads(read_utf8_text(defaults_path))
            for k in ("model", "formatter", "tool_output", "agents", "policies"):
                assert_true(k in ddata, f"dotagents/.agents/opencode.defaults.json has '{k}'")
            assert_true(bool(((ddata.get("agents") or {}).get("title") or {}).get("model")), "dotagents/.agents/opencode.defaults.json has 'agents.title.model'")
        except Exception as exc:
            assert_true(False, f"dotagents/.agents/opencode.defaults.json is valid JSON: {exc}")

    hook_script = dot_root / ".agents" / "hooks" / "session-start.mjs"
    assert_true(hook_script.is_file(), "SessionStart hook exists: dotagents/.agents/hooks/session-start.mjs")
    if hook_script.is_file():
        assert_true(not has_bom(hook_script), "session-start.mjs has no BOM")
        node_exe = shutil.which("node")
        if node_exe:
            res = subprocess.run([node_exe, "--check", str(hook_script)], capture_output=True)
            assert_true(res.returncode == 0, "session-start.mjs passes 'node --check'")
        else:
            print("[SKIP] node --check skipped (node not in PATH)")

    # 5. Scripts, encodings & EOL
    print("\n== Scripts & encodings ==")
    setup_py = REPO_ROOT / "setup.py"
    assert_true(setup_py.is_file(), "setup.py exists")
    if setup_py.is_file():
        raw_py = setup_py.read_bytes()
        assert_true(not raw_py.startswith(b"\xef\xbb\xbf"), "setup.py: UTF-8 without BOM")
        assert_true(b"\r" not in raw_py, "setup.py: LF line endings (no CR)")
        try:
            compile(raw_py.decode("utf-8"), str(setup_py), "exec")
            assert_true(True, "setup.py: compiles without syntax errors")
        except SyntaxError as exc:
            assert_true(False, f"setup.py: syntax error: {exc}")

    setup_cmd = REPO_ROOT / "setup.cmd"
    if setup_cmd.is_file():
        raw_cmd = setup_cmd.read_bytes()
        assert_true(not raw_cmd.startswith(b"\xef\xbb\xbf"), "setup.cmd: UTF-8 without BOM")
        has_crlf = (b"\r\n" in raw_cmd) and (b"\n" not in raw_cmd.replace(b"\r\n", b""))
        assert_true(has_crlf, "setup.cmd: CRLF line endings")

    hooks_dir = REPO_ROOT / ".githooks"
    bash_exe = find_posix_bash()
    shell_files = [
        p for p in repo_files
        if (p == REPO_ROOT / "setup") or (p.suffix == ".sh") or (p.parent == hooks_dir)
    ]
    assert_true(len(shell_files) > 0, f"Found {len(shell_files)} shell/hook files")
    for sf in shell_files:
        rel = to_slash(sf.relative_to(REPO_ROOT))
        raw = sf.read_bytes()
        assert_true(not raw.startswith(b"\xef\xbb\xbf"), f"{rel}: UTF-8 without BOM")
        assert_true(b"\r" not in raw, f"{rel}: LF line endings (no CR)")
        if bash_exe:
            res = subprocess.run([bash_exe, "-n", str(sf)], capture_output=True)
            assert_true(res.returncode == 0, f"{rel}: passes bash -n")

    ps1_files = [p for p in repo_files if p.suffix == ".ps1"]
    ps_exe = shutil.which("powershell.exe") if IS_WINDOWS else None
    for pf in ps1_files:
        rel = to_slash(pf.relative_to(REPO_ROOT))
        assert_true(has_bom(pf), f"{rel}: UTF-8 with BOM")
        if ps_exe:
            cmd = (
                f"$t=$null;$e=$null;"
                f"$null=[System.Management.Automation.Language.Parser]::ParseFile('{str(pf)}',[ref]$t,[ref]$e);"
                f"exit @($e).Count"
            )
            res = subprocess.run([ps_exe, "-NoProfile", "-Command", cmd], capture_output=True)
            assert_true(res.returncode == 0, f"{rel}: parses without errors")

    no_bom_exts = {".md", ".json", ".jsonc", ".mjs", ".lua"}
    no_bom_names = {".gitignore", ".gitattributes", "setup.cmd"}
    no_bom_files = [p for p in repo_files if (p.suffix in no_bom_exts) or (p.name in no_bom_names)]
    for nf in no_bom_files:
        rel = to_slash(nf.relative_to(REPO_ROOT))
        assert_true(not has_bom(nf), f"{rel}: UTF-8 without BOM")

    # 6. Portability
    print("\n== Portability ==")
    users = {u for u in (os.environ.get("USERNAME", ""), os.environ.get("USER", ""), getpass.getuser()) if u}
    portable = True
    for rf in repo_files:
        rel = to_slash(rf.relative_to(REPO_ROOT))
        try:
            content = read_utf8_text(rf)
        except Exception as exc:
            assert_true(False, f"Could not read {rel}: {exc}")
            portable = False
            continue
        for u in users:
            pat = re.compile(rf"([A-Za-z]:[/\\]+Users[/\\]+{re.escape(u)}|/(?:home|Users)/{re.escape(u)}(?:/|$))", re.IGNORECASE)
            if pat.search(content):
                assert_true(False, f"Hardcoded machine path for user in {rel}")
                portable = False
    assert_true(portable, f"No hardcoded user paths in {len(repo_files)} files")

    # 7. Git executable permissions
    print("\n== Git executable permissions ==")
    git_exe = shutil.which("git")
    if (REPO_ROOT / ".git").exists() and git_exe:
        for rel in EXEC_TARGETS:
            res = subprocess.run([git_exe, "-C", str(REPO_ROOT), "ls-files", "-s", "--", rel], capture_output=True, text=True)
            is_exec = (res.returncode == 0) and bool(re.match(r"^100755\s", res.stdout.strip()))
            assert_true(is_exec, f"{rel}: git mode is 100755")
    else:
        print("[SKIP] Git mode check skipped")

    # 8. Global wiring
    print("\n== Global wiring ==")
    if skip_global:
        print("[SKIP] Global wiring checks skipped (--skip-global)")
    elif not STATE_FILE.is_file():
        print("[SKIP] .dotfiles-state.json not present yet (run ./setup)")
    else:
        assert_true(not has_bom(STATE_FILE), ".dotfiles-state.json has no BOM")
        if (REPO_ROOT / ".git").exists() and git_exe:
            hp = subprocess.run([git_exe, "-C", str(REPO_ROOT), "config", "--local", "--get", "core.hooksPath"], capture_output=True, text=True)
            assert_true(hp.stdout.strip() == ".githooks", "git config --local core.hooksPath is .githooks")
        found_state, saved_mods = read_saved_state()
        assert_true(found_state, ".dotfiles-state.json has valid modules")

        if "nvim" in saved_mods:
            nvim_link = get_nvim_link_path(home)
            nvim_src = REPO_ROOT / "nvim"
            ok_nvim = (
                nvim_link is not None
                and os.path.lexists(nvim_link)
                and is_link_or_junction(nvim_link)
                and get_link_target_normalized(nvim_link) == normalize_path(nvim_src)
            )
            assert_true(ok_nvim, f"{nvim_link} link/junction points to dotfiles/nvim")

        if "dotagents" in saved_mods:
            exp_skills = f"{dot_slash}/.agents/skills"
            exp_common = f"{dot_slash}/.agents/rules/common"
            exp_cmd = f"{dot_slash}/.agents/rules/commander"

            for fname, wanted in (("skills.json", [exp_skills]), ("rules.json", [exp_common, exp_cmd])):
                fpath = home / ".gemini" / "config" / fname
                assert_true(fpath.is_file(), f"Global {fname} exists")
                if fpath.is_file():
                    st = get_json_state(fpath)
                    assert_true(not st["error"], f"Global {fname} parses as JSON")
                    if st["obj"] is not None:
                        paths = [to_slash((e or {}).get("path", "")) for e in (st["obj"].get("entries") or []) if isinstance(e, dict)]
                        for w in wanted:
                            assert_true(w in paths, f"Global {fname} references {w}")

            hooks_path = home / ".gemini" / "config" / "hooks.json"
            assert_true(hooks_path.is_file(), "Global hooks.json exists")
            if hooks_path.is_file():
                assert_true(not has_bom(hooks_path), "Global hooks.json has no BOM")
                hst = get_json_state(hooks_path)
                if hst["obj"] is not None:
                    assert_true("agentcontrol-session-start" not in hst["obj"], "Global hooks.json has no legacy agentcontrol-session-start entry")
                    sess = ((hst["obj"].get("dotagents-session-start") or {}).get("SessionStart") or [])
                    cmds = [to_slash(h.get("command", "")) for h in sess if isinstance(h, dict)]
                    assert_true(len(cmds) > 0, "Global hooks.json SessionStart has an entry")
                    assert_true(any(f"{dot_slash}/.agents/hooks/session-start.mjs" in c for c in cmds), "Global hooks.json SessionStart references the hook script")

            skills_src = dot_root / ".agents" / "skills"
            skills_exp = normalize_path(skills_src)
            ag_link = home / ".agents" / "skills"
            assert_true(os.path.lexists(ag_link) and is_link_or_junction(ag_link) and get_link_target_normalized(ag_link) == skills_exp, "~/.agents/skills link points to dotagents/.agents/skills")
            cl_link = home / ".claude" / "skills"
            if os.path.lexists(cl_link):
                assert_true(is_link_or_junction(cl_link) and get_link_target_normalized(cl_link) == skills_exp, "~/.claude/skills link points to dotagents/.agents/skills")

            oc_path = get_opencode_config_path(home)
            assert_true(oc_path.is_file(), "Global opencode.jsonc exists")
            if oc_path.is_file():
                ost = get_json_state(oc_path)
                assert_true(not ost["error"] and ost["obj"] is not None, "Global opencode.jsonc parses cleanly")
                if ost["obj"] is not None:
                    oc = ost["obj"]
                    if "provider" not in oc:
                        bak = Path(str(oc_path) + ".bak")
                        if bak.is_file():
                            bst = get_json_state(bak)
                            if bst["obj"] and "provider" in bst["obj"]:
                                assert_true(False, "Global opencode.jsonc lost the 'provider' key")
                    instr = oc.get("instructions")
                    norm_instr = [to_slash(x) for x in instr] if isinstance(instr, list) else []
                    only_common = isinstance(instr, list) and (not any("rules/commander" in x for x in norm_instr)) and (f"{exp_common}/env-and-safety.md" in norm_instr)
                    assert_true(only_common, "Global opencode.jsonc instructions are an array of rules/common only")
                    if isinstance(instr, list):
                        for raw_i in instr:
                            if raw_i is None:
                                continue
                            s_i = str(raw_i)
                            if re.match(r"^https?://", s_i):
                                continue
                            res_i = Path(home / s_i[2:]) if (s_i.startswith("~/") or s_i.startswith("~\\")) else Path(s_i)
                            assert_true(res_i.is_file(), f"Global opencode.jsonc instruction '{s_i}' exists")
                    assert_true(oc.get("model") == "opencode-go/deepseek-v4.1-flash", "Global opencode.jsonc 'model' matches defaults")
                    assert_true(oc.get("formatter") is True, "Global opencode.jsonc 'formatter' is true")
                    assert_true((oc.get("tool_output") or {}).get("max_lines") is not None, "Global opencode.jsonc has 'tool_output.max_lines'")
                    assert_true(((oc.get("agents") or {}).get("title") or {}).get("model") == "opencode/deepseek-v4.1-flash-free", "Global opencode.jsonc 'agents.title.model' matches defaults")
                    policies = oc.get("policies")
                    denies = isinstance(policies, list) and any(
                        isinstance(p, dict) and p.get("action") == "skill.use" and p.get("resource") == "delegate-opencode" and p.get("effect") == "deny"
                        for p in policies
                    )
                    assert_true(denies, "Global opencode.jsonc policies deny skill.use for delegate-opencode")

    print(f"\nSummary: {pass_count} passed, {fail_count} failed")
    return 0 if fail_count == 0 else 1


# --- Main CLI entrypoint ---

def main(argv: list) -> int:
    all_mode = False
    check_only = False
    update_mode = False
    validate_mode = False
    skip_global = False
    sync_saved = False
    skip_hook = False
    skip_claude = False
    show_help_flag = False
    raw_module_tokens = []

    positional_only = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if positional_only:
            raw_module_tokens.append(arg)
            i += 1
            continue
        if arg == "--":
            positional_only = True
            i += 1
            continue
        if arg in ("--help", "-h", "-Help", "-?"):
            show_help_flag = True
        elif arg in ("--all", "-a", "-All"):
            all_mode = True
        elif arg in ("--check", "-CheckOnly"):
            check_only = True
        elif arg in ("--update", "-u", "-Update"):
            update_mode = True
        elif arg in ("--validate", "-Validate"):
            validate_mode = True
        elif arg in ("--skip-global", "-SkipGlobal", "-SkipGlobalCheck"):
            skip_global = True
        elif arg in ("--sync-saved", "-SyncSaved"):
            sync_saved = True
        elif arg in ("--skip-hook", "-SkipHook"):
            skip_hook = True
        elif arg in ("--skip-claude", "-SkipClaude"):
            skip_claude = True
        elif arg in ("--modules", "-m", "-Modules"):
            if i + 1 >= len(argv):
                print(f"Missing value for {arg}", file=sys.stderr)
                return 1
            i += 1
            raw_module_tokens.append(argv[i])
        elif re.match(r"^(--modules|-m|-Modules)=", arg):
            raw_module_tokens.append(arg.split("=", 1)[1])
        elif arg.startswith("-"):
            print(f"Unknown option: {arg}", file=sys.stderr)
            show_help()
            return 1
        else:
            raw_module_tokens.append(arg)
        i += 1

    if show_help_flag:
        show_help()
        return 0

    if skip_global and not validate_mode:
        print("--skip-global can only be used with --validate.", file=sys.stderr)
        return 1

    if validate_mode:
        if all_mode or raw_module_tokens or update_mode or sync_saved or check_only:
            print("Cannot combine --validate with setup/update/check flags or module arguments.", file=sys.stderr)
            return 1
        return run_validate(skip_global)

    has_explicit = len(raw_module_tokens) > 0
    if all_mode and has_explicit:
        print("Cannot combine --all and explicit module names.", file=sys.stderr)
        return 1
    if sync_saved and (all_mode or has_explicit or update_mode):
        print("Cannot combine --sync-saved with --all, module names, or --update.", file=sys.stderr)
        return 1

    explicit_selected = None
    if all_mode:
        explicit_selected = canonical_module_names()
    elif has_explicit:
        try:
            explicit_selected = resolve_modules(raw_module_tokens)
            if not explicit_selected:
                print("No valid modules specified.", file=sys.stderr)
                return 1
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    if update_mode:
        if not (REPO_ROOT / ".git").exists():
            print(f"Not a git repository: {REPO_ROOT}", file=sys.stderr)
            return 1
        git_exe = shutil.which("git")
        if not git_exe:
            print("git command not found in PATH.", file=sys.stderr)
            return 1
        env = os.environ.copy()
        env["DOTFILES_SKIP_HOOK"] = "1"
        res = subprocess.run([git_exe, "-C", str(REPO_ROOT), "pull", "--ff-only"], env=env)
        if res.returncode != 0:
            print(f"git pull --ff-only failed (exit {res.returncode}). Resolve conflicts before syncing.", file=sys.stderr)
            return 1

    if sync_saved:
        found, saved = read_saved_state()
        if not found:
            return 0
        selected_modules = saved
    elif explicit_selected is not None:
        selected_modules = explicit_selected
    elif update_mode:
        found, saved = read_saved_state()
        if not found:
            print("Pull succeeded, but no saved selection (.dotfiles-state.json) was found. Run ./setup to choose modules.")
            return 0
        selected_modules = saved
    elif check_only:
        found, saved = read_saved_state()
        selected_modules = saved if found else canonical_module_names()
    else:
        found, saved = read_saved_state()
        initial = saved if found else canonical_module_names()
        action, selected_modules = select_modules_interactive(initial)
        if action == "cancel":
            return 0
        if action == "error":
            return 1

    home = get_home_dir()
    all_rows = []
    all_ok = True
    for mod in selected_modules:
        if mod == "dotagents":
            ok, rows = sync_dotagents(home, check_only, skip_claude)
        elif mod == "nvim":
            ok, rows = sync_nvim(home, check_only)
        else:
            ok, rows = False, [(mod, "", "[ERROR]", "No handler registered")]
        all_rows.extend(rows)
        if not ok:
            all_ok = False

    if (not check_only) and all_ok:
        if not sync_saved:
            save_modules_state(selected_modules)
        if (not skip_hook) and (REPO_ROOT / ".git").exists():
            git_exe = shutil.which("git")
            if git_exe:
                cur_hp = subprocess.run([git_exe, "-C", str(REPO_ROOT), "config", "--local", "--get", "core.hooksPath"], capture_output=True, text=True)
                if cur_hp.stdout.strip() != ".githooks":
                    cfg = subprocess.run([git_exe, "-C", str(REPO_ROOT), "config", "--local", "core.hooksPath", ".githooks"])
                    if cfg.returncode != 0:
                        print("[WARN] Failed to configure git core.hooksPath = .githooks", file=sys.stderr)

    mode_label = "check-only" if check_only else "apply"
    print_table(f"Dotfiles setup summary ({mode_label}) - modules: {', '.join(selected_modules)}", all_rows)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
