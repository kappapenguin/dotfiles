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
from urllib.parse import unquote

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

IS_WINDOWS = sys.platform == "win32"
REPO_ROOT = Path(__file__).resolve().parent
STATE_FILE = REPO_ROOT / ".dotfiles-state.json"

VALID_TRIGGERS = {"always_on", "glob", "model_decision", "manual"}
EXEC_TARGETS = ("setup", "setup.py", ".githooks/post-merge", ".githooks/post-rewrite")

JSONC_COMMENT_RE = re.compile(r'("(?:\\.|[^"\\])*")|(?://[^\r\n]*|/\*.*?\*/)', re.DOTALL)
JSONC_COMMA_RE = re.compile(r'("(?:\\.|[^"\\])*")|,(\s*[}\]])', re.DOTALL)
FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
NEG_TRIGGER_RE = re.compile(r"(?i)\b(don't|do not|never)\s+use\b")
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
RULE_PATH_RE = re.compile(r"(?:^|/)\.agents/rules/(?:common|commander)/[^/]+\.md$")
README_SKILL_ROW_RE = re.compile(r"(?m)^\|\s*`([a-z0-9]+(?:-[a-z0-9]+)*)`\s*\|")
COMMON_FORBIDDEN_RE = re.compile(r"(delegate_task|opencode-delegation|providerInstanceId)")


# --- Platform path helpers ---

def get_home_dir() -> Path:
    key = "USERPROFILE" if IS_WINDOWS else "HOME"
    val = os.environ.get(key, "").strip()
    return Path(val) if val else Path.home()


def get_xdg_config_dir(home: Path) -> Path:
    val = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(val) if val else (home / ".config")


def get_nvim_link_path(home: Path):
    if IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "").strip()
        return (Path(local) / "nvim") if local else None
    return get_xdg_config_dir(home) / "nvim"


def get_opencode_config_path(home: Path) -> Path:
    return (home / ".config" if IS_WINDOWS else get_xdg_config_dir(home)) / "opencode" / "opencode.jsonc"


def to_slash(path) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def strip_win_prefix(s: str) -> str:
    if s.startswith("\\\\?\\UNC\\"):
        return "\\\\" + s[8:]
    return s[4:] if s.startswith("\\\\?\\") else s


def normalize_path(path) -> str:
    s = strip_win_prefix(str(path))
    return os.path.normcase(os.path.normpath(os.path.abspath(s))) if IS_WINDOWS else os.path.realpath(s)


def is_subpath(child: Path, parent: Path) -> bool:
    try:
        p_norm = normalize_path(parent)
        return os.path.commonpath([normalize_path(child), p_norm]) == p_norm
    except ValueError:
        return False


# --- Encoding & JSONC helpers ---

def has_bom(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(3) == b"\xef\xbb\xbf"
    except OSError:
        return False


def read_utf8(path: Path) -> str:
    with open(path, "r", encoding="utf-8-sig") as f:
        return f.read()


def write_utf8_no_bom(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def remove_jsonc_extras(text: str) -> str:
    text = text.lstrip("\ufeff")
    if not text.strip():
        return ""
    no_comments = JSONC_COMMENT_RE.sub(lambda m: m.group(1) or "", text)
    return JSONC_COMMA_RE.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(2), no_comments)


def get_json_state(path: Path) -> dict:
    state = {"exists": False, "has_bom": False, "obj": None, "error": ""}
    if not path.is_file():
        return state
    state["exists"] = True
    try:
        raw = path.read_bytes()
        state["has_bom"] = raw.startswith(b"\xef\xbb\xbf")
        cleaned = remove_jsonc_extras(raw.decode("utf-8-sig"))
        parsed = json.loads(cleaned) if cleaned.strip() else {}
        parsed = {} if parsed is None else parsed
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
    desired: dict,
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
        if (not state["has_bom"]) and (state["obj"] == desired):
            return (component, str(path), "[OK]", ok_detail)
        if check_only:
            return (component, str(path), "[PENDING]", "Unexpected BOM" if state["has_bom"] else "Content differs")
    elif check_only:
        return (component, str(path), "[PENDING]", "File missing")

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if exists:
            shutil.copyfile(path, str(path) + ".bak")
        text = json.dumps(desired, indent=2, ensure_ascii=False) + "\n"
        json.loads(text)
        write_utf8_no_bom(path, text)
        return (component, str(path), "[UPDATED]", update_detail if exists else create_detail)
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
        return IS_WINDOWS and bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except OSError:
        return False


def get_link_target_normalized(path: Path) -> str:
    try:
        raw = strip_win_prefix(os.readlink(path))
    except OSError:
        return ""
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


def sync_link(component: str, link_path: Path, target_path: Path, check_only: bool):
    kind = "Junction" if IS_WINDOWS else "Symlink"
    if not target_path.is_dir():
        return (component, str(link_path), "[ERROR]", f"Source missing: {target_path}")
    expected = normalize_path(target_path)

    if not os.path.lexists(link_path):
        if check_only:
            return (component, str(link_path), "[PENDING]", f"{kind} missing")
        try:
            create_dir_link(target_path, link_path)
            return (component, str(link_path), "[UPDATED]", f"{kind} -> {target_path}")
        except OSError as exc:
            return (component, str(link_path), "[ERROR]", f"Failed to create {kind.lower()}: {exc}")

    if not is_link_or_junction(link_path):
        if check_only:
            return (component, str(link_path), "[PENDING]", "Real directory/file exists; will back up to *.bak.<timestamp> and link")
        try:
            bak_path = backup_real_path(link_path)
            create_dir_link(target_path, link_path)
            return (component, str(link_path), "[UPDATED]", f"Backed up to {bak_path}; {kind} -> {target_path}")
        except OSError as exc:
            return (component, str(link_path), "[ERROR]", f"Failed to back up and create {kind.lower()} (close any open terminal/editor using it): {exc}")

    current = get_link_target_normalized(link_path)
    if current == expected:
        return (component, str(link_path), "[OK]", f"{kind} points to target")
    if check_only:
        return (component, str(link_path), "[PENDING]", f"{kind} points elsewhere: {current}" if current else f"{kind} points elsewhere")
    try:
        remove_link(link_path)
        create_dir_link(target_path, link_path)
        return (component, str(link_path), "[UPDATED]", f"{kind} -> {target_path}")
    except OSError as exc:
        return (component, str(link_path), "[ERROR]", f"Failed to replace {kind.lower()}: {exc}")


# --- Module handlers & declarative registry ---

def _merge_opencode_config(oc_desired: dict, defaults: dict, dot_slash: str, common_rules: list, home: Path) -> dict:
    rules_prefix = f"{dot_slash}/.agents/rules/"
    instructions, seen = [], set()
    for entry in (oc_desired.get("instructions") if isinstance(oc_desired.get("instructions"), list) else []):
        if entry is None:
            continue
        entry_text = str(entry)
        norm = entry_text.replace("\\", "/")
        if norm.lower().startswith(rules_prefix.lower()):
            continue
        if (not re.match(r"^https?://", norm)) and RULE_PATH_RE.search(norm):
            resolved = (home / entry_text[2:]) if (entry_text.startswith("~/") or entry_text.startswith("~\\")) else Path(entry_text)
            if not resolved.is_file():
                continue
        if norm not in seen:
            instructions.append(entry_text)
            seen.add(norm)
    for rp in common_rules:
        if rp not in seen:
            instructions.append(rp)
            seen.add(rp)
    oc_desired["instructions"] = instructions

    for key in ("model", "formatter", "tool_output"):
        if key in defaults:
            oc_desired[key] = copy.deepcopy(defaults[key])

    agents = oc_desired.get("agents") if isinstance(oc_desired.get("agents"), dict) else {}
    for k, v in (defaults.get("agents") if isinstance(defaults.get("agents"), dict) else {}).items():
        agents[k] = copy.deepcopy(v)
    oc_desired["agents"] = agents

    policies = [p for p in (oc_desired.get("policies") if isinstance(oc_desired.get("policies"), list) else []) if isinstance(p, dict)]
    sigs = {(str(p.get("action", "")), str(p.get("resource", "")), str(p.get("effect", ""))) for p in policies}
    for p in (defaults.get("policies") if isinstance(defaults.get("policies"), list) else []):
        if isinstance(p, dict):
            sig = (str(p.get("action", "")), str(p.get("resource", "")), str(p.get("effect", "")))
            if sig not in sigs:
                policies.append(copy.deepcopy(p))
                sigs.add(sig)
    oc_desired["policies"] = policies
    return oc_desired


def sync_dotagents(home: Path, check_only: bool, skip_claude: bool):
    dot_root = REPO_ROOT / "dotagents"
    dot_slash = to_slash(dot_root)
    rows = []

    if shutil.which("node") is None:
        print("[WARN] 'node' command not found in PATH; Antigravity SessionStart hook requires Node.js at runtime.", file=sys.stderr)

    gemini_dir = home / ".gemini" / "config"
    rows.append(sync_json_object(
        "Antigravity skills.json", gemini_dir / "skills.json",
        {"entries": [{"path": f"{dot_slash}/.agents/skills"}]},
        get_json_state(gemini_dir / "skills.json"), check_only,
    ))
    rows.append(sync_json_object(
        "Antigravity rules.json", gemini_dir / "rules.json",
        {"entries": [{"path": f"{dot_slash}/.agents/rules/common"}, {"path": f"{dot_slash}/.agents/rules/commander"}]},
        get_json_state(gemini_dir / "rules.json"), check_only,
    ))

    hooks_json = gemini_dir / "hooks.json"
    hooks_state = get_json_state(hooks_json)
    if hooks_state["error"]:
        rows.append(sync_json_object("Antigravity hooks.json", hooks_json, {}, hooks_state, check_only))
    else:
        hooks_desired = copy.deepcopy(hooks_state["obj"]) if hooks_state["obj"] is not None else {}
        hooks_desired.pop("agentcontrol-session-start", None)
        hooks_desired["dotagents-session-start"] = {
            "SessionStart": [{"type": "command", "command": f'node "{dot_slash}/.agents/hooks/session-start.mjs"', "timeout": 5}]
        }
        rows.append(sync_json_object(
            "Antigravity hooks.json", hooks_json, hooks_desired, hooks_state, check_only,
            ok_detail="SessionStart hook already current",
            create_detail="Created with SessionStart hook",
            update_detail="Upserted SessionStart hook (backup written)",
        ))

    skills_target = dot_root / ".agents" / "skills"
    rows.append(sync_link("Generic agents skill link", home / ".agents" / "skills", skills_target, check_only))
    if not skip_claude:
        rows.append(sync_link("Claude skill link", home / ".claude" / "skills", skills_target, check_only))

    common_rules_dir = dot_root / ".agents" / "rules" / "common"
    common_rules = [to_slash(p) for p in sorted(common_rules_dir.iterdir(), key=lambda p: p.name) if p.is_file() and p.suffix == ".md"] if common_rules_dir.is_dir() else []

    oc_path = get_opencode_config_path(home)
    defaults_path = dot_root / ".agents" / "opencode.defaults.json"
    try:
        defaults = json.loads(read_utf8(defaults_path)) if defaults_path.is_file() else None
        defaults_err = "File missing" if not defaults_path.is_file() else ("" if isinstance(defaults, dict) else "Empty or non-object JSON document")
    except Exception as exc:
        defaults, defaults_err = None, f"Invalid JSON: {exc}"

    if defaults_err:
        rows.append(("OpenCode defaults", str(defaults_path), "[ERROR]", defaults_err))
    else:
        oc_state = get_json_state(oc_path)
        if oc_state["error"]:
            rows.append(("OpenCode instructions", str(oc_path), "[ERROR]", f"Cannot parse existing JSONC: {oc_state['error']}"))
        else:
            base = copy.deepcopy(oc_state["obj"]) if oc_state["obj"] is not None else {"$schema": "https://opencode.ai/config.json"}
            try:
                oc_desired = _merge_opencode_config(base, defaults, dot_slash, common_rules, home)
                rows.append(sync_json_object(
                    "OpenCode instructions", oc_path, oc_desired, oc_state, check_only,
                    ok_detail="defaults/instructions already current",
                    create_detail="Created with defaults and rules/common instructions",
                    update_detail="Updated defaults and rules/common instructions (backup written)",
                ))
            except Exception as exc:
                rows.append(("OpenCode instructions", str(oc_path), "[ERROR]", f"Failed to build JSON: {exc}"))

    return all(r[2] != "[ERROR]" for r in rows), rows


def validate_global_dotagents(home: Path, assert_true):
    dot_root = REPO_ROOT / "dotagents"
    dot_slash = to_slash(dot_root)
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
            sess = (hst["obj"].get("dotagents-session-start") or {}).get("SessionStart") or []
            cmds = [to_slash(h.get("command", "")) for h in sess if isinstance(h, dict)]
            assert_true(len(cmds) > 0, "Global hooks.json SessionStart has an entry")
            assert_true(any(f"{dot_slash}/.agents/hooks/session-start.mjs" in c for c in cmds), "Global hooks.json SessionStart references the hook script")

    skills_exp = normalize_path(dot_root / ".agents" / "skills")
    ag_link = home / ".agents" / "skills"
    assert_true(os.path.lexists(ag_link) and is_link_or_junction(ag_link) and get_link_target_normalized(ag_link) == skills_exp, "~/.agents/skills link points to dotagents/.agents/skills")
    cl_link = home / ".claude" / "skills"
    if os.path.lexists(cl_link):
        assert_true(is_link_or_junction(cl_link) and get_link_target_normalized(cl_link) == skills_exp, "~/.claude/skills link points to dotagents/.agents/skills")

    oc_path = get_opencode_config_path(home)
    assert_true(oc_path.is_file(), "Global opencode.jsonc exists")
    if not oc_path.is_file():
        return
    ost = get_json_state(oc_path)
    assert_true(not ost["error"] and ost["obj"] is not None, "Global opencode.jsonc parses cleanly")
    if ost["obj"] is None:
        return

    oc = ost["obj"]
    bak = Path(str(oc_path) + ".bak")
    if "provider" not in oc and bak.is_file():
        bst = get_json_state(bak)
        if bst["obj"] and "provider" in bst["obj"]:
            assert_true(False, "Global opencode.jsonc lost the 'provider' key")

    instr = oc.get("instructions")
    norm_instr = [to_slash(x) for x in instr] if isinstance(instr, list) else []
    assert_true(
        isinstance(instr, list) and (not any("rules/commander" in x for x in norm_instr)) and (f"{exp_common}/env-and-safety.md" in norm_instr),
        "Global opencode.jsonc instructions are an array of rules/common only",
    )
    if isinstance(instr, list):
        for raw_i in instr:
            if raw_i is None or re.match(r"^https?://", str(raw_i)):
                continue
            s_i = str(raw_i)
            res_i = (home / s_i[2:]) if (s_i.startswith("~/") or s_i.startswith("~\\")) else Path(s_i)
            assert_true(res_i.is_file(), f"Global opencode.jsonc instruction '{s_i}' exists")

    try:
        defaults = json.loads(read_utf8(dot_root / ".agents" / "opencode.defaults.json"))
    except Exception as exc:
        assert_true(False, f"Could not load opencode.defaults.json for global comparison: {exc}")
        return

    assert_true(oc.get("model") == defaults.get("model"), "Global opencode.jsonc 'model' matches defaults")
    assert_true(oc.get("formatter") is defaults.get("formatter"), "Global opencode.jsonc 'formatter' matches defaults")
    assert_true(oc.get("tool_output") == defaults.get("tool_output"), "Global opencode.jsonc 'tool_output' matches defaults")
    for k, v in (defaults.get("agents") or {}).items():
        assert_true(((oc.get("agents") or {}).get(k)) == v, f"Global opencode.jsonc 'agents.{k}' matches defaults")
    oc_policies = oc.get("policies")
    oc_sigs = {(p.get("action"), p.get("resource"), p.get("effect")) for p in oc_policies if isinstance(p, dict)} if isinstance(oc_policies, list) else set()
    for p in (defaults.get("policies") or []):
        if isinstance(p, dict):
            assert_true(
                isinstance(oc_policies, list) and (p.get("action"), p.get("resource"), p.get("effect")) in oc_sigs,
                f"Global opencode.jsonc policies include {p.get('action')}:{p.get('resource')}:{p.get('effect')}",
            )


def make_dir_link_module(name: str, desc: str, source_rel: str, link_resolver, env_hint: str):
    def _sync(home: Path, check_only: bool, _skip_claude: bool):
        link_path = link_resolver(home)
        if link_path is None:
            return False, [(f"{name} config", env_hint, "[ERROR]", f"Target directory environment variable missing ({env_hint})")]
        row = sync_link(f"{name} config", link_path, REPO_ROOT / source_rel, check_only)
        return (row[2] != "[ERROR]"), [row]

    def _validate(home: Path, assert_true):
        link_path = link_resolver(home)
        src = REPO_ROOT / source_rel
        ok = link_path is not None and os.path.lexists(link_path) and is_link_or_junction(link_path) and get_link_target_normalized(link_path) == normalize_path(src)
        assert_true(ok, f"{link_path} link/junction points to {source_rel}")

    return {"name": name, "desc": desc, "sync": _sync, "validate": _validate}


MODULES = [
    {"name": "dotagents", "desc": "Agent rules, skills, hooks, and OpenCode defaults", "sync": sync_dotagents, "validate": validate_global_dotagents},
    make_dir_link_module("nvim", "Neovim (LazyVim) configuration", "nvim", get_nvim_link_path, "%LOCALAPPDATA%\\nvim"),
]
MODULE_MAP = {m["name"]: m for m in MODULES}


# --- Validation helpers ---

def find_posix_bash():
    if not IS_WINDOWS:
        return shutil.which("bash")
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
    return path_bash if (path_bash and not re.search(r"[\\/]Windows[\\/]system32[\\/]bash\.exe$", path_bash, re.IGNORECASE)) else None


def parse_frontmatter(text: str):
    m = FRONTMATTER_RE.match(text)
    return m.group(1) if m else None


def get_frontmatter_value(fm: str, key: str):
    m = re.search(rf"(?m)^{re.escape(key)}:[ \t]*(.*)$", fm)
    if not m:
        return None
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val


def _validate_skills(dot_root: Path, assert_true):
    print("\n== Skills ==")
    skills_dir = dot_root / ".agents" / "skills"
    skill_dirs = sorted([d for d in skills_dir.iterdir() if d.is_dir()], key=lambda d: d.name) if skills_dir.is_dir() else []
    assert_true(len(skill_dirs) > 0, f"Found {len(skill_dirs)} skill directories under dotagents/.agents/skills")
    for sdir in skill_dirs:
        sname, sfile, pfx = sdir.name, sdir / "SKILL.md", f"Skill '{sdir.name}'"
        if not sfile.is_file():
            assert_true(False, f"{pfx}: SKILL.md is missing")
            continue
        assert_true(not has_bom(sfile), f"{pfx}: SKILL.md has no BOM")
        stext = read_utf8(sfile)
        fm = parse_frontmatter(stext)
        assert_true(fm is not None, f"{pfx}: has YAML frontmatter")
        if fm is None:
            continue
        dname = get_frontmatter_value(fm, "name")
        assert_true(bool(dname and dname.strip()), f"{pfx}: frontmatter name is set")
        if dname and dname.strip():
            assert_true(dname == sname, f"{pfx}: name matches folder")
            assert_true(bool(SKILL_NAME_RE.match(dname)), f"{pfx}: name is kebab-case")
            assert_true(len(dname) <= 64, f"{pfx}: name <= 64 characters")
        desc = get_frontmatter_value(fm, "description")
        assert_true(bool(desc and desc.strip()), f"{pfx}: description is set")
        assert_true((not desc) or len(desc) <= 200, f"{pfx}: description <= 200 characters")
        assert_true(bool(desc and NEG_TRIGGER_RE.search(desc)), f"{pfx}: description has a negative trigger")
        assert_true(sfile.stat().st_size <= 2500, f"{pfx}: SKILL.md <= 2,500 bytes")
        assert_true(len(stext.splitlines()) <= 40, f"{pfx}: SKILL.md <= 40 lines")
        for lm in MD_LINK_RE.finditer(stext):
            lt = lm.group(1).strip()
            if lt.startswith("<") and ">" in lt:
                lt = lt[1:lt.index(">")]
            lt = re.sub(r"#.*$", "", lt.split()[0] if lt.split() else "")
            if lt and not re.match(r"^(https?://|#|mailto:)", lt) and not os.path.isabs(lt):
                assert_true((sdir / unquote(lt)).exists(), f"{pfx}: link '{lt}' resolves")
    return [d.name for d in skill_dirs]


def _validate_rules(dot_root: Path, assert_true):
    print("\n== Rules ==")
    common_dir = dot_root / ".agents" / "rules" / "common"
    for rdir in (common_dir, dot_root / ".agents" / "rules" / "commander"):
        rel_dir = to_slash(rdir.relative_to(REPO_ROOT))
        if not rdir.is_dir():
            assert_true(False, f"Rule directory is missing: {rel_dir}")
            continue
        rfiles = sorted([p for p in rdir.iterdir() if p.is_file() and p.suffix == ".md"], key=lambda p: p.name)
        assert_true(len(rfiles) > 0, f"Found {len(rfiles)} rule files in {rel_dir}")
        for rfile in rfiles:
            pfx = f"Rule '{to_slash(rfile.relative_to(REPO_ROOT))}'"
            assert_true(not has_bom(rfile), f"{pfx}: no BOM")
            rtext = read_utf8(rfile)
            fm = parse_frontmatter(rtext)
            assert_true(fm is not None, f"{pfx}: has YAML frontmatter")
            if fm is not None:
                assert_true(get_frontmatter_value(fm, "trigger") in VALID_TRIGGERS, f"{pfx}: trigger is valid")
            if rdir == common_dir:
                assert_true(not COMMON_FORBIDDEN_RE.search(rtext), f"{pfx}: no delegation terms in rules/common")
            assert_true(len(rtext.splitlines()) <= 25, f"{pfx}: <= 25 lines")
            assert_true(rfile.stat().st_size <= 1800, f"{pfx}: <= 1,800 bytes")


def _validate_dotagents_docs(dot_root: Path, skill_names: list, assert_true):
    print("\n== dotagents docs ==")
    agents_md = dot_root / "AGENTS.md"
    assert_true(agents_md.is_file(), "dotagents/AGENTS.md exists")
    if agents_md.is_file():
        assert_true(not has_bom(agents_md), "dotagents/AGENTS.md has no BOM")
        assert_true(len(read_utf8(agents_md).splitlines()) <= 20, "dotagents/AGENTS.md <= 20 lines")
        assert_true(agents_md.stat().st_size <= 1500, "dotagents/AGENTS.md <= 1,500 bytes")
    readme_md = dot_root / "README.md"
    assert_true(readme_md.is_file(), "dotagents/README.md exists")
    if readme_md.is_file():
        rtext = read_utf8(readme_md)
        for sname in skill_names:
            assert_true(f"`{sname}`" in rtext, f"dotagents/README.md documents skill '{sname}'")
        for rm in README_SKILL_ROW_RE.finditer(rtext):
            assert_true(rm.group(1) in skill_names, f"dotagents/README.md skill row '{rm.group(1)}' matches an existing skill")


def _validate_manifests(dot_root: Path, assert_true):
    print("\n== Local manifests & hooks ==")
    rules_json = dot_root / ".agents" / "rules.json"
    assert_true(rules_json.is_file(), "Local manifest exists: dotagents/.agents/rules.json")
    if rules_json.is_file():
        assert_true(not has_bom(rules_json), "dotagents/.agents/rules.json has no BOM")
        try:
            entries = json.loads(read_utf8(rules_json)).get("entries") or []
            assert_true(len(entries) > 0, "dotagents/.agents/rules.json has entries")
            for ent in entries:
                ep = str((ent or {}).get("path", "")).strip()
                if not ep:
                    assert_true(False, "dotagents/.agents/rules.json entry has a path")
                    continue
                abs_ent = Path(ep) if os.path.isabs(ep) else (dot_root / ep)
                assert_true(is_subpath(abs_ent, dot_root), f"dotagents/.agents/rules.json entry '{ep}' is inside dotagents")
                assert_true(abs_ent.exists(), f"dotagents/.agents/rules.json entry '{ep}' exists")
        except Exception as exc:
            assert_true(False, f"dotagents/.agents/rules.json is valid JSON: {exc}")

    defaults_path = dot_root / ".agents" / "opencode.defaults.json"
    assert_true(defaults_path.is_file(), "Local defaults exist: dotagents/.agents/opencode.defaults.json")
    if defaults_path.is_file():
        assert_true(not has_bom(defaults_path), "dotagents/.agents/opencode.defaults.json has no BOM")
        try:
            ddata = json.loads(read_utf8(defaults_path))
            for k in ("model", "formatter", "tool_output", "agents", "policies"):
                assert_true(k in ddata, f"dotagents/.agents/opencode.defaults.json has '{k}'")
            assert_true(bool(((ddata.get("agents") or {}).get("title") or {}).get("model")), "dotagents/.agents/opencode.defaults.json has 'agents.title.model'")
        except Exception as exc:
            assert_true(False, f"dotagents/.agents/opencode.defaults.json is valid JSON: {exc}")

    hook_mjs = dot_root / ".agents" / "hooks" / "session-start.mjs"
    assert_true(hook_mjs.is_file(), "SessionStart hook exists: dotagents/.agents/hooks/session-start.mjs")
    if hook_mjs.is_file():
        assert_true(not has_bom(hook_mjs), "session-start.mjs has no BOM")
        node_exe = shutil.which("node")
        if node_exe:
            assert_true(subprocess.run([node_exe, "--check", str(hook_mjs)], capture_output=True).returncode == 0, "session-start.mjs passes 'node --check'")
        else:
            print("[SKIP] node --check skipped (node not in PATH)")


def _validate_encodings_and_git(repo_files: list, assert_true):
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
        assert_true((b"\r\n" in raw_cmd) and (b"\n" not in raw_cmd.replace(b"\r\n", b"")), "setup.cmd: CRLF line endings")

    hooks_dir, bash_exe = REPO_ROOT / ".githooks", find_posix_bash()
    shell_files = [p for p in repo_files if (p == REPO_ROOT / "setup") or (p.suffix == ".sh") or (p.parent == hooks_dir)]
    assert_true(len(shell_files) > 0, f"Found {len(shell_files)} shell/hook files")
    for sf in shell_files:
        rel, raw = to_slash(sf.relative_to(REPO_ROOT)), sf.read_bytes()
        assert_true(not raw.startswith(b"\xef\xbb\xbf"), f"{rel}: UTF-8 without BOM")
        assert_true(b"\r" not in raw, f"{rel}: LF line endings (no CR)")
        if bash_exe:
            assert_true(subprocess.run([bash_exe, "-n", str(sf)], capture_output=True).returncode == 0, f"{rel}: passes bash -n")

    ps_exe = shutil.which("powershell.exe") if IS_WINDOWS else None
    for pf in [p for p in repo_files if p.suffix == ".ps1"]:
        rel = to_slash(pf.relative_to(REPO_ROOT))
        assert_true(has_bom(pf), f"{rel}: UTF-8 with BOM")
        if ps_exe:
            env = os.environ.copy()
            env["DOTFILES_PS1_CHECK"] = str(pf)
            cmd = "$t=$null;$e=$null;$null=[System.Management.Automation.Language.Parser]::ParseFile($env:DOTFILES_PS1_CHECK,[ref]$t,[ref]$e);exit @($e).Count"
            assert_true(subprocess.run([ps_exe, "-NoProfile", "-Command", cmd], capture_output=True, env=env).returncode == 0, f"{rel}: parses without errors")

    for nf in [p for p in repo_files if p.suffix in {".md", ".json", ".jsonc", ".mjs", ".lua"} or p.name in {".gitignore", ".gitattributes"}]:
        assert_true(not has_bom(nf), f"{to_slash(nf.relative_to(REPO_ROOT))}: UTF-8 without BOM")

    print("\n== Portability ==")
    users = {u for u in (os.environ.get("USERNAME", ""), os.environ.get("USER", ""), getpass.getuser()) if u}
    user_pats = [re.compile(rf"([A-Za-z]:[/\\]+Users[/\\]+{re.escape(u)}|/(?:home|Users)/{re.escape(u)}(?:/|$))", re.IGNORECASE) for u in users]
    portable = True
    for rf in repo_files:
        rel = to_slash(rf.relative_to(REPO_ROOT))
        try:
            content = read_utf8(rf)
        except Exception as exc:
            assert_true(False, f"Could not read {rel}: {exc}")
            portable = False
            continue
        if any(pat.search(content) for pat in user_pats):
            assert_true(False, f"Hardcoded machine path for user in {rel}")
            portable = False
    assert_true(portable, f"No hardcoded user paths in {len(repo_files)} files")

    print("\n== Git executable permissions ==")
    git_exe = shutil.which("git")
    if (REPO_ROOT / ".git").exists() and git_exe:
        for rel in EXEC_TARGETS:
            res = subprocess.run([git_exe, "-C", str(REPO_ROOT), "ls-files", "-s", "--", rel], capture_output=True, text=True)
            assert_true((res.returncode == 0) and bool(re.match(r"^100755\s", res.stdout.strip())), f"{rel}: git mode is 100755")
    else:
        print("[SKIP] Git mode check skipped")


def run_validate(skip_global: bool) -> int:
    pass_count = fail_count = 0

    def assert_true(cond: bool, msg: str):
        nonlocal pass_count, fail_count
        print(f"[{'PASS' if cond else 'FAIL'}] {msg}")
        if cond:
            pass_count += 1
        else:
            fail_count += 1

    repo_files = sorted(
        Path(root) / fn
        for root, dirs, files in os.walk(REPO_ROOT)
        for _ in [dirs.__setitem__(slice(None), sorted(d for d in dirs if d != ".git"))]
        for fn in sorted(files)
        if (Path(root) / fn) != STATE_FILE and not re.search(r"\.bak($|\.)", fn)
    )
    dot_root = REPO_ROOT / "dotagents"
    skill_names = _validate_skills(dot_root, assert_true)
    _validate_rules(dot_root, assert_true)
    _validate_dotagents_docs(dot_root, skill_names, assert_true)
    _validate_manifests(dot_root, assert_true)
    _validate_encodings_and_git(repo_files, assert_true)

    print("\n== Global wiring ==")
    if skip_global:
        print("[SKIP] Global wiring checks skipped (--skip-global)")
    elif not STATE_FILE.is_file():
        print("[SKIP] .dotfiles-state.json not present yet (run ./setup)")
    else:
        assert_true(not has_bom(STATE_FILE), ".dotfiles-state.json has no BOM")
        git_exe = shutil.which("git")
        if (REPO_ROOT / ".git").exists() and git_exe:
            hp = subprocess.run([git_exe, "-C", str(REPO_ROOT), "config", "--local", "--get", "core.hooksPath"], capture_output=True, text=True)
            assert_true(hp.stdout.strip() == ".githooks", "git config --local core.hooksPath is .githooks")
        found_state, saved_mods = read_saved_state()
        assert_true(found_state, ".dotfiles-state.json has valid modules")
        home = get_home_dir()
        for mod in saved_mods:
            MODULE_MAP[mod]["validate"](home, assert_true)

    print(f"\nSummary: {pass_count} passed, {fail_count} failed")
    return 0 if fail_count == 0 else 1


# --- Module selection, state & CLI ---

def resolve_modules(raw_tokens: list) -> list:
    valid_map = {name.lower(): name for name in MODULE_MAP}
    resolved = []
    for raw in raw_tokens:
        for tok in (p.strip() for p in str(raw).split(",") if p.strip()):
            canon = valid_map.get(tok.lower())
            if canon is None:
                raise ValueError(f"Unknown module '{tok}'. Valid modules: {', '.join(MODULE_MAP)}")
            if canon not in resolved:
                resolved.append(canon)
    return resolved


def read_saved_state():
    if not STATE_FILE.is_file():
        return False, []
    try:
        data = json.loads(read_utf8(STATE_FILE))
        if not isinstance(data, dict) or "modules" not in data:
            return False, []
        raw = data["modules"]
        mods = resolve_modules(raw if isinstance(raw, list) else [raw])
        return (len(mods) > 0), mods
    except Exception as exc:
        print(f"[WARN] Could not read {STATE_FILE}: {exc}", file=sys.stderr)
        return False, []


def select_modules_interactive(initial: list):
    selected, had_input = set(initial), False
    while True:
        print(f"\nDotfiles setup ({REPO_ROOT})")
        for idx, mod in enumerate(MODULES, start=1):
            mark = "[x]" if mod["name"] in selected else "[ ]"
            print(f"  [{idx}] {mark} {mod['name']:<12} - {mod['desc']}")
        sys.stdout.write(f"Select modules (1-{len(MODULES)} to toggle, 'a'=all, 'n'=none, 'q'=quit, Enter=apply): ")
        sys.stdout.flush()
        line = sys.stdin.readline()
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
            selected = set(MODULE_MAP)
            continue
        if low in ("n", "none"):
            selected.clear()
            continue
        for tok in re.split(r"[\s,]+", trimmed):
            if tok.isdigit() and 1 <= int(tok) <= len(MODULES):
                name = MODULES[int(tok) - 1]["name"]
                selected.symmetric_difference_update({name})
            elif tok:
                print(f"Invalid selection '{tok}'. Enter 1-{len(MODULES)}, 'a', 'n', 'q', or Enter.")
    return "apply", [m["name"] for m in MODULES if m["name"] in selected]


def show_help():
    lines = [
        "setup - cross-platform dotfiles setup, update, and validation", "", "Usage:",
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
        "  ./setup --help                   Show this help (-h)", "", "Available modules:",
    ] + [f"  - {m['name']:<12} {m['desc']}" for m in MODULES]
    print("\n".join(lines))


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


BOOL_FLAGS = {
    "--help": "help", "-h": "help", "-Help": "help", "-?": "help",
    "--all": "all", "-a": "all", "-All": "all",
    "--check": "check", "-CheckOnly": "check",
    "--update": "update", "-u": "update", "-Update": "update",
    "--validate": "validate", "-Validate": "validate",
    "--skip-global": "skip_global", "-SkipGlobal": "skip_global", "-SkipGlobalCheck": "skip_global",
    "--sync-saved": "sync_saved", "-SyncSaved": "sync_saved",
    "--skip-hook": "skip_hook", "-SkipHook": "skip_hook",
    "--skip-claude": "skip_claude", "-SkipClaude": "skip_claude",
}


def main(argv: list) -> int:
    opts = {v: False for v in set(BOOL_FLAGS.values())}
    raw_tokens, pos_only, i = [], False, 0
    while i < len(argv):
        arg = argv[i]
        if pos_only:
            raw_tokens.append(arg)
        elif arg == "--":
            pos_only = True
        elif arg in BOOL_FLAGS:
            opts[BOOL_FLAGS[arg]] = True
        elif arg in ("--modules", "-m", "-Modules"):
            if i + 1 >= len(argv):
                print(f"Missing value for {arg}", file=sys.stderr)
                return 1
            i += 1
            raw_tokens.append(argv[i])
        elif re.match(r"^(--modules|-m|-Modules)=", arg):
            raw_tokens.append(arg.split("=", 1)[1])
        elif arg.startswith("-"):
            print(f"Unknown option: {arg}", file=sys.stderr)
            show_help()
            return 1
        else:
            raw_tokens.append(arg)
        i += 1

    if opts["help"]:
        show_help()
        return 0
    if opts["skip_global"] and not opts["validate"]:
        print("--skip-global can only be used with --validate.", file=sys.stderr)
        return 1
    if opts["validate"]:
        if opts["all"] or raw_tokens or opts["update"] or opts["sync_saved"] or opts["check"]:
            print("Cannot combine --validate with setup/update/check flags or module arguments.", file=sys.stderr)
            return 1
        return run_validate(opts["skip_global"])
    if opts["all"] and raw_tokens:
        print("Cannot combine --all and explicit module names.", file=sys.stderr)
        return 1
    if opts["sync_saved"] and (opts["all"] or raw_tokens or opts["update"]):
        print("Cannot combine --sync-saved with --all, module names, or --update.", file=sys.stderr)
        return 1

    explicit = None
    if opts["all"]:
        explicit = list(MODULE_MAP)
    elif raw_tokens:
        try:
            explicit = resolve_modules(raw_tokens)
            if not explicit:
                print("No valid modules specified.", file=sys.stderr)
                return 1
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    if opts["update"]:
        git_exe = shutil.which("git")
        if not (REPO_ROOT / ".git").exists() or not git_exe:
            print("git repository or git command not available.", file=sys.stderr)
            return 1
        env = os.environ.copy()
        env["DOTFILES_SKIP_HOOK"] = "1"
        res = subprocess.run([git_exe, "-C", str(REPO_ROOT), "pull", "--ff-only"], env=env)
        if res.returncode != 0:
            print(f"git pull --ff-only failed (exit {res.returncode}). Resolve conflicts before syncing.", file=sys.stderr)
            return 1

    found_saved, saved = read_saved_state()
    if opts["sync_saved"]:
        if not found_saved:
            return 0
        selected_modules = saved
    elif explicit is not None:
        selected_modules = explicit
    elif opts["update"]:
        if not found_saved:
            print("Pull succeeded, but no saved selection (.dotfiles-state.json) was found. Run ./setup to choose modules.")
            return 0
        selected_modules = saved
    elif opts["check"]:
        selected_modules = saved if found_saved else list(MODULE_MAP)
    else:
        action, selected_modules = select_modules_interactive(saved if found_saved else list(MODULE_MAP))
        if action != "apply":
            return 0 if action == "cancel" else 1

    home, all_rows, all_ok = get_home_dir(), [], True
    for mod in selected_modules:
        ok, rows = MODULE_MAP[mod]["sync"](home, opts["check"], opts["skip_claude"])
        all_rows.extend(rows)
        all_ok = all_ok and ok

    if (not opts["check"]) and all_ok:
        if not opts["sync_saved"]:
            write_utf8_no_bom(STATE_FILE, json.dumps({"modules": list(selected_modules)}, indent=2, ensure_ascii=False) + "\n")
        git_exe = shutil.which("git")
        if (not opts["skip_hook"]) and (REPO_ROOT / ".git").exists() and git_exe:
            hp = subprocess.run([git_exe, "-C", str(REPO_ROOT), "config", "--local", "--get", "core.hooksPath"], capture_output=True, text=True)
            if hp.stdout.strip() != ".githooks":
                if subprocess.run([git_exe, "-C", str(REPO_ROOT), "config", "--local", "core.hooksPath", ".githooks"]).returncode != 0:
                    print("[WARN] Failed to configure git core.hooksPath = .githooks", file=sys.stderr)

    print_table(f"Dotfiles setup summary ({'check-only' if opts['check'] else 'apply'}) - modules: {', '.join(selected_modules)}", all_rows)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
