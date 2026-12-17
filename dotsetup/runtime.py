"""Shared runtime access to facade-owned state and pure constants."""

import re
import sys
from pathlib import Path

VALID_TRIGGERS = {"always_on", "glob", "model_decision", "manual"}
GENERATED_MODE_REL = Path("dotagents") / "generated" / "opencode-mode.md"
GENERATED_LOCAL_MODE_REL = Path("dotagents") / "generated" / "opencode-local-mode.md"
GENERATED_LOCAL_OPENCODE_REL = Path("dotagents") / "generated" / "opencode.local.jsonc"
MAX_FILE_BACKUPS = 5
BACKUP_SEQ_LIMIT = 1000
BOM_BYTES = b"\xef\xbb\xbf"
UNSET = object()

MANAGED_BLOCK_START = (
    "<!-- dotagents:start (managed by dotfiles/setup.py; do not edit inside) -->"
)
MANAGED_BLOCK_END = "<!-- dotagents:end -->"
MANAGED_BLOCK_RE = re.compile(
    r"<!--\s*dotagents:start\b.*?-->.*?<!--\s*dotagents:end\s*-->[ \t]*\r?\n?",
    re.DOTALL,
)

JSONC_COMMENT_RE = re.compile(
    r'("(?:\\.|[^"\\])*")|(?://[^\r\n]*|/\*.*?\*/)', re.DOTALL
)
JSONC_COMMA_RE = re.compile(r'("(?:\\.|[^"\\])*")|,(\s*[}\]])', re.DOTALL)
FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MCP_ENV_VAR_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
NEG_TRIGGER_RE = re.compile(r"(?i)\b(don't|do not|never)\s+use\b")
MD_LINK_RE = re.compile(r"\[[^\[\]]*\]\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
README_SKILL_ROW_RE = re.compile(r"(?m)^\|\s*`([a-z0-9]+(?:-[a-z0-9]+)*)`\s*\|")
GENERIC_FORBIDDEN_RE = re.compile(
    r"(?i)(T3 Code|Antigravity|OpenCode|delegate_task|orchestrator_capabilities"
    r"|providerInstanceId|t3_thread_|GEMINI\.md|opencode\.jsonc|session-start\.mjs"
    r"|delegate-opencode|review-batch|\.gemini\b|\.claude\b)"
)
PORTABILITY_PATH_RE = re.compile(
    # Split literals so this pattern does not flag its own source text.
    r"(?:(?i:[A-Za-z]:[/\\]+Users[/\\]+[^\s/\\`\"'<>]+)"
    r"|(?<![A-Za-z0-9._~:/-])/(?:home|"
    r"Users)/[^\s/\\`\"'<>]+"
    r"|(?i:(?<![A-Za-z0-9._~:/-])/(?:mnt/)?[A-Za-z]/"
    r"Users/[^\s/\\`\"'<>]+))"
)
SECRET_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(
        r"(?<![A-Za-z0-9_-])sk-(?:(?:proj|svcacct|ant-[a-z0-9]+)-)?[A-Za-z0-9_-]{20,}"
    ),
    re.compile(r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{16}"),
    re.compile(r"(?<![A-Za-z0-9_])glpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_])gab(?:_|[ors]_)[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"(?<![A-Za-z0-9_-])xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(
        r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    ),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)

BOOL_FLAGS = {
    "--help": "help",
    "-h": "help",
    "--all": "all",
    "-a": "all",
    "--check": "check",
    "--update": "update",
    "-u": "update",
    "--validate": "validate",
    "--test": "test",
    "--skip-global": "skip_global",
    "--allow-worktree": "allow_worktree",
    "--sync-saved": "sync_saved",
    "--skip-hook": "skip_hook",
    "--no-skip-hook": "no_skip_hook",
    "--skip-claude": "skip_claude",
    "--no-skip-claude": "no_skip_claude",
}

CANONICAL_FLAGS = {}
for _flag, _key in BOOL_FLAGS.items():
    if _flag.startswith("--"):
        CANONICAL_FLAGS.setdefault(_key, _flag)
del _flag, _key


def core_or_none():
    """Return the active setup.py facade if registered, else None."""
    return sys.modules.get("_dotfiles_setup")


def core():
    """Resolve the active setup.py facade at call time (not import time)."""
    return sys.modules["_dotfiles_setup"]


def repo_root():
    return core().REPO_ROOT


def state_file():
    return core().STATE_FILE


def is_windows():
    mod = core_or_none()
    return mod.IS_WINDOWS if mod is not None else (sys.platform == "win32")


def validation_cache():
    return core()._VALIDATION_CACHE


def set_validation_cache(value):
    core()._VALIDATION_CACHE = value


def shutil_mod():
    return core().shutil


def subprocess_mod():
    return core().subprocess


def modules():
    return core().MODULES


def module_map():
    return core().MODULE_MAP


def label_with_detail(label: str, err: str) -> str:
    return f"{label} ({err})" if err else label


def local_mode_mod():
    from . import local_mode

    return local_mode
