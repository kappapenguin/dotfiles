"""Python AST hygiene: imports, duplicate definitions, and dead functions."""

import ast

from .paths import repo_rel


def _string_constants(node) -> list:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        names = []
        for elt in node.elts:
            names.extend(_string_constants(elt))
        return names
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _string_constants(node.left) + _string_constants(node.right)
    return []


def _module_all_names(tree) -> list:
    names = []
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.op, ast.Add):
            targets, value = [stmt.target], stmt.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            names.extend(_string_constants(value))
    return names


MAX_FUNCTION_LINES = 80


def _collect_function_lengths(tree) -> list:
    out = []
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.end_lineno
        ):
            out.append((node.name, node.end_lineno - node.lineno + 1))
    return out


def _check_python_function_lengths(rel: str, fn_lengths: list, assert_true):
    too_long = [(n, ln) for n, ln in fn_lengths if ln >= MAX_FUNCTION_LINES]
    if too_long:
        for name, ln in too_long:
            assert_true(
                False,
                f"{rel}: function '{name}' is < {MAX_FUNCTION_LINES} lines ({ln}L)",
            )
    elif fn_lengths:
        assert_true(
            True,
            f"{rel}: all {len(fn_lengths)} functions are < {MAX_FUNCTION_LINES} lines",
        )


def _collect_python_ast_facts(tree):
    imported, loaded, attrs = set(), set(), set()
    name_stmt_counts = {}
    seen_defs, dup_defs = set(), []
    top_fn_entries = []
    for stmt in tree.body:
        s_loads = set()
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                nid = node.id
                loaded.add(nid)
                s_loads.add(nid)
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                attrs.add(node.attr)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    if bound != "_":
                        imported.add(bound)
            elif isinstance(node, ast.ImportFrom) and node.module != "__future__":
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    bound = alias.asname or alias.name
                    if bound != "_":
                        imported.add(bound)
        for nid in s_loads:
            name_stmt_counts[nid] = name_stmt_counts.get(nid, 0) + 1
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if stmt.name in seen_defs:
                dup_defs.append(stmt.name)
            seen_defs.add(stmt.name)
            if isinstance(
                stmt, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) and not stmt.name.startswith("__"):
                top_fn_entries.append((stmt.name, s_loads))
    return {
        "imported": imported,
        "loaded": loaded,
        "attrs": attrs,
        "name_stmt_counts": name_stmt_counts,
        "seen_defs": seen_defs,
        "dup_defs": dup_defs,
        "top_fn_entries": top_fn_entries,
        "fn_lengths": _collect_function_lengths(tree),
        "all_names": set(_module_all_names(tree)),
    }


def _check_python_import_hygiene(
    rel: str, imported: set, loaded: set, assert_true, all_names: set = None
):
    used = loaded | (all_names or set())
    unused_imports = sorted(imported - used)
    if unused_imports:
        for name in unused_imports:
            assert_true(False, f"{rel}: import '{name}' is used")
    elif imported:
        assert_true(True, f"{rel}: all {len(imported)} imports are used")


def _check_python_dup_defs(rel: str, seen_defs: set, dup_defs: list, assert_true):
    if dup_defs:
        for name in dup_defs:
            assert_true(False, f"{rel}: no duplicate top-level definition '{name}'")
    elif seen_defs:
        assert_true(
            True, f"{rel}: no duplicate top-level definitions ({len(seen_defs)})"
        )


def _check_python_dead_functions(
    rel: str,
    top_fn_entries: list,
    name_stmt_counts: dict,
    assert_true,
    extra_used: set = None,
):
    extra = extra_used or set()
    dead_fns = [
        name
        for name, s_loads in top_fn_entries
        if name not in extra
        and name_stmt_counts.get(name, 0) - (1 if name in s_loads else 0) <= 0
    ]
    if dead_fns:
        for name in dead_fns:
            if name.startswith("_"):
                assert_true(False, f"{rel}: private helper '{name}' is used")
            else:
                assert_true(False, f"{rel}: function '{name}' is used")
    elif top_fn_entries:
        assert_true(
            True, f"{rel}: all {len(top_fn_entries)} top-level functions are used"
        )


def _finalize_python_group_hygiene(group: dict, assert_true):
    entries = group.get("entries", [])
    if not entries:
        return
    total_counts = {}
    group_all, group_attrs = set(), set()
    seen_owner, cross_dups = {}, {}
    for pyf, rel, facts in entries:
        _check_python_import_hygiene(
            rel, facts["imported"], facts["loaded"], assert_true, facts["all_names"]
        )
        _check_python_dup_defs(rel, facts["seen_defs"], facts["dup_defs"], assert_true)
        group_all |= facts["all_names"]
        group_attrs |= facts["attrs"]
        for name, count in facts["name_stmt_counts"].items():
            total_counts[name] = total_counts.get(name, 0) + count
        for name in facts["seen_defs"]:
            if name in seen_owner:
                cross_dups.setdefault(rel, []).append(name)
            else:
                seen_owner[name] = rel
    for rel, names in cross_dups.items():
        for name in names:
            assert_true(False, f"{rel}: no duplicate top-level definition '{name}'")
    extra_used = group_all | group_attrs
    for pyf, rel, facts in entries:
        if "tests" not in pyf.parts:
            _check_python_dead_functions(
                rel,
                facts["top_fn_entries"],
                total_counts,
                assert_true,
                extra_used=extra_used,
            )
        _check_python_function_lengths(rel, facts["fn_lengths"], assert_true)


def _check_python_ast_hygiene(
    pyf, tree, assert_true, source_text: str = "", group=None
):
    rel = repo_rel(pyf)
    facts = _collect_python_ast_facts(tree)
    if group is not None:
        group.setdefault("entries", []).append((pyf, rel, facts))
        return
    _check_python_import_hygiene(
        rel, facts["imported"], facts["loaded"], assert_true, facts["all_names"]
    )
    _check_python_dup_defs(rel, facts["seen_defs"], facts["dup_defs"], assert_true)
    if "tests" not in pyf.parts:
        _check_python_dead_functions(
            rel,
            facts["top_fn_entries"],
            facts["name_stmt_counts"],
            assert_true,
            extra_used=facts["all_names"],
        )
    _check_python_function_lengths(rel, facts["fn_lengths"], assert_true)
