"""Command-line parsing, selection, update/test modes, and main entry."""

import os
import re
import sys

from . import registry, runtime
from . import validate as validate_mod


def _help_text() -> str:
    lines = [
        "setup - cross-platform dotfiles setup, update, and validation",
        "",
        "Usage:",
        "  ./setup                          Interactive module selection and apply",
        "  ./setup --all                    Apply all modules without prompt (-a)",
        "  ./setup nvim                     Apply specific module(s) by name",
        "  ./setup dotagents nvim           Apply multiple modules",
        "  ./setup --modules dotagents,nvim Apply comma-separated modules (-m)",
        "  ./setup --check                  Check status without making changes (non-zero on pending/error)",
        "  ./setup --sync-saved             Re-apply the saved module selection without prompts",
        "  ./setup --update                 git pull --ff-only and sync saved modules (-u)",
        "  ./setup --validate               Run validation checks (add --skip-global for local only)",
        "  ./setup --test                   Run unit test suite",
        "  ./setup --allow-worktree         Allow applying from a linked git worktree",
        "  ./setup --skip-hook              Do not configure git core.hooksPath",
        "  ./setup --no-skip-hook           Re-enable git core.hooksPath setup",
        "  ./setup --skip-claude            Skip ~/.claude sync (skills, CLAUDE.md, settings.json)",
        "  ./setup --no-skip-claude         Re-enable ~/.claude sync",
        "  ./setup --help                   Show this help (-h)",
        "",
        "Available modules:",
    ] + [f"  - {m['name']:<12} {m.get('desc', '')}" for m in runtime.modules()]
    return "\n".join(lines)


def show_help():
    print(_help_text())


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


def _parse_cli_args(argv: list):
    opts = {v: False for v in set(runtime.BOOL_FLAGS.values())}
    raw_tokens, pos_only, i = [], False, 0
    while i < len(argv):
        arg = argv[i]
        if pos_only:
            raw_tokens.append(arg)
        elif arg == "--":
            pos_only = True
        elif arg in runtime.BOOL_FLAGS:
            opts[runtime.BOOL_FLAGS[arg]] = True
        elif arg in ("--modules", "-m"):
            if i + 1 >= len(argv):
                print(f"Missing value for {arg}", file=sys.stderr)
                return None, None, 1
            i += 1
            raw_tokens.append(argv[i])
        elif re.match(r"^(--modules|-m)=", arg):
            raw_tokens.append(arg.split("=", 1)[1])
        elif arg.startswith("-"):
            print(f"Unknown option: {arg}", file=sys.stderr)
            show_help()
            return None, None, 1
        else:
            raw_tokens.append(arg)
        i += 1
    return opts, raw_tokens, None


def _validate_cli_flags(opts: dict, raw_tokens: list):
    if opts["skip_claude"] and opts["no_skip_claude"]:
        print("Cannot combine --skip-claude and --no-skip-claude.", file=sys.stderr)
        return 1
    if opts["skip_hook"] and opts["no_skip_hook"]:
        print("Cannot combine --skip-hook and --no-skip-hook.", file=sys.stderr)
        return 1
    if opts["update"] and opts["check"]:
        print("Cannot combine --update and --check.", file=sys.stderr)
        return 1
    if opts["skip_global"] and not opts["validate"]:
        print("--skip-global can only be used with --validate.", file=sys.stderr)
        return 1
    if opts["validate"]:
        if (
            opts["all"]
            or raw_tokens
            or opts["update"]
            or opts["sync_saved"]
            or opts["check"]
            or opts["skip_claude"]
            or opts["no_skip_claude"]
            or opts["skip_hook"]
            or opts["no_skip_hook"]
            or opts["allow_worktree"]
        ):
            print(
                "Cannot combine --validate with setup/update/check/skip flags or module arguments.",
                file=sys.stderr,
            )
            return 1
    if opts["all"] and raw_tokens:
        print("Cannot combine --all and explicit module names.", file=sys.stderr)
        return 1
    if opts["sync_saved"] and (opts["all"] or raw_tokens or opts["update"]):
        print(
            "Cannot combine --sync-saved with --all, module names, or --update.",
            file=sys.stderr,
        )
        return 1
    return None


def _run_update_mode(opts: dict, explicit, raw_tokens: list) -> int:
    env = os.environ.copy()
    env["DOTFILES_SKIP_HOOK"] = "1"
    res = runtime.core()._run_git(["pull", "--ff-only"], env=env)
    if res is None:
        print("git repository or git command not available.", file=sys.stderr)
        return 1
    if res.returncode != 0:
        print(
            f"git pull --ff-only failed (exit {res.returncode}). Resolve conflicts before syncing.",
            file=sys.stderr,
        )
        return 1
    if (not opts["all"]) and (not raw_tokens) and (not runtime.state_file().is_file()):
        print(
            "Pull succeeded, but no saved selection (.dotfiles-state.json) was found. Run ./setup to choose modules."
        )
        return 0
    child_args = [
        runtime.CANONICAL_FLAGS[key]
        for key in (
            "skip_claude",
            "no_skip_claude",
            "skip_hook",
            "no_skip_hook",
            "allow_worktree",
        )
        if opts[key]
    ]
    if opts["all"]:
        child_args.append("--all")
    elif explicit:
        child_args.extend(["--", *explicit])
    else:
        child_args.append("--sync-saved")
    return (
        runtime.subprocess_mod()
        .run([sys.executable, str(runtime.repo_root() / "setup.py"), *child_args])
        .returncode
    )


def _run_test_mode(opts: dict, raw_tokens: list) -> int:
    test_conflicts = [
        flag
        for key, flag in runtime.CANONICAL_FLAGS.items()
        if key not in {"help", "test"} and opts[key]
    ]
    if test_conflicts or raw_tokens:
        print(
            f"Cannot combine --test with setup flags or module arguments ({', '.join(test_conflicts) or 'module names'}).",
            file=sys.stderr,
        )
        return 1
    return (
        runtime.subprocess_mod()
        .run(
            [
                sys.executable,
                "-m",
                "unittest",
                "discover",
                "-s",
                str(runtime.repo_root() / "tests"),
            ]
        )
        .returncode
    )


def _resolve_explicit_modules(opts: dict, raw_tokens: list):
    if opts["all"]:
        return list(runtime.module_map()), None
    if not raw_tokens:
        return None, None
    try:
        explicit = registry.resolve_modules(raw_tokens)
        if not explicit:
            print("No valid modules specified.", file=sys.stderr)
            return None, 1
        return explicit, None
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return None, 1


def _worktree_guard_error(opts: dict, in_worktree: bool):
    if in_worktree and (not opts["check"]) and (not opts["allow_worktree"]):
        print(
            f"[ERROR] Refusing to apply global links/configs from a linked git worktree ({runtime.repo_root()}). Run from the main checkout or pass --allow-worktree.",
            file=sys.stderr,
        )
        return 1
    return None


def _execute_apply(opts: dict, explicit):
    found_saved, saved, saved_opts = registry.read_saved_state()
    effective_skip_claude = registry._effective_skip_flag(
        opts["skip_claude"], opts["no_skip_claude"], saved_opts["skip_claude"]
    )
    effective_skip_hook = registry._effective_skip_flag(
        opts["skip_hook"], opts["no_skip_hook"], saved_opts["skip_hook"]
    )
    is_full_selection = opts["all"] or (
        explicit is None and not opts["sync_saved"] and not opts["check"]
    )
    is_explicit_subset = (explicit is not None) and (not opts["all"])
    selected_modules, selection_err = registry._resolve_selection(
        opts, found_saved, saved, explicit
    )
    if selected_modules is None:
        return selection_err
    home = runtime.core().get_home_dir()
    all_rows, all_ok, succeeded_modules = registry._apply_modules(
        selected_modules, home, opts["check"], effective_skip_claude
    )
    if not opts["check"]:
        all_ok = registry._finalize_apply(
            opts,
            saved,
            selected_modules,
            succeeded_modules,
            all_ok,
            is_full_selection,
            is_explicit_subset,
            effective_skip_claude,
            effective_skip_hook,
        )
    print_table(
        f"Dotfiles setup summary ({'check-only' if opts['check'] else 'apply'}) - modules: {', '.join(selected_modules)}",
        all_rows,
    )
    if opts["check"] and any(r[2] == "[PENDING]" for r in all_rows):
        return 1
    return 0 if all_ok else 1


def _run_apply_mode(opts: dict, raw_tokens: list, explicit) -> int:
    in_worktree = runtime.core().is_linked_git_worktree()
    guard_err = _worktree_guard_error(opts, in_worktree)
    if guard_err is not None:
        return guard_err
    if opts["update"]:
        return _run_update_mode(opts, explicit, raw_tokens)
    if in_worktree and (not opts["check"]):
        print(
            f"[WARN] Running setup from a linked git worktree ({runtime.repo_root()}); global links and configs will point to this worktree.",
            file=sys.stderr,
        )
    return _execute_apply(opts, explicit)


def main(argv: list) -> int:
    opts, raw_tokens, parse_err = _parse_cli_args(argv)
    if parse_err is not None:
        return parse_err
    if opts["help"]:
        show_help()
        return 0
    if opts["test"]:
        return _run_test_mode(opts, raw_tokens)
    flag_err = _validate_cli_flags(opts, raw_tokens)
    if flag_err is not None:
        return flag_err
    if opts["validate"]:
        return validate_mod.run_validate(opts["skip_global"])
    explicit, explicit_err = _resolve_explicit_modules(opts, raw_tokens)
    if explicit_err is not None:
        return explicit_err
    return _run_apply_mode(opts, raw_tokens, explicit)
