"""Repository documentation, skills, rules, and structure validation."""

import os
import re
from urllib.parse import unquote

from . import runtime
from .bytesio import _cached_byte_length
from .manifests import (
    get_frontmatter_value,
    load_dotagents_rule_files,
    parse_frontmatter,
)
from .paths import repo_rel, to_slash

MAX_ALWAYS_ON_TOTAL_BYTES = 3200


def _try_read_utf8(path, label: str, assert_true):
    try:
        return runtime.core().read_utf8(path)
    except (OSError, UnicodeDecodeError) as exc:
        assert_true(False, f"{label}: cannot read as UTF-8: {exc}")
        return None


def _strip_md_code(text: str) -> str:
    text = re.sub(r"(?:```.*?```|~~~.*?~~~)", "", text, flags=re.DOTALL)
    return re.sub(r"(`+)[^\r\n]*?\1", "", text)


def _validate_md_links(doc_path, text: str, label: str, assert_true):
    for lm in runtime.MD_LINK_RE.finditer(_strip_md_code(text)):
        raw_target = lm.group(1).strip()
        if raw_target.startswith("<") and ">" in raw_target:
            target = raw_target[1 : raw_target.index(">")]
        else:
            parts = raw_target.split()
            target = parts[0] if parts else ""
        target = re.sub(r"#.*$", "", target)
        if (
            target
            and not re.match(r"^(https?://|#|mailto:)", target)
            and not os.path.isabs(target)
        ):
            assert_true(
                (doc_path.parent / unquote(target)).exists(),
                f"{label}: link '{target}' resolves",
            )


def _validate_skills(dot_root, assert_true):
    print("\n== Skills ==")
    skills_dir = dot_root / ".agents" / "skills"
    skill_dirs = (
        sorted([d for d in skills_dir.iterdir() if d.is_dir()], key=lambda d: d.name)
        if skills_dir.is_dir()
        else []
    )
    assert_true(
        len(skill_dirs) > 0,
        f"Found {len(skill_dirs)} skill directories under dotagents/.agents/skills",
    )
    for sdir in skill_dirs:
        sname, sfile, pfx = sdir.name, sdir / "SKILL.md", f"Skill '{sdir.name}'"
        if not sfile.is_file():
            assert_true(False, f"{pfx}: SKILL.md is missing")
            continue
        stext = _try_read_utf8(sfile, pfx, assert_true)
        if stext is None:
            continue
        fm = parse_frontmatter(stext)
        assert_true(fm is not None, f"{pfx}: has YAML frontmatter")
        if fm is None:
            continue
        dname = get_frontmatter_value(fm, "name")
        assert_true(bool(dname and dname.strip()), f"{pfx}: frontmatter name is set")
        if dname and dname.strip():
            assert_true(dname == sname, f"{pfx}: name matches folder")
            assert_true(
                bool(runtime.SKILL_NAME_RE.match(dname)), f"{pfx}: name is kebab-case"
            )
            assert_true(len(dname) <= 64, f"{pfx}: name <= 64 characters")
        desc = get_frontmatter_value(fm, "description")
        assert_true(bool(desc and desc.strip()), f"{pfx}: description is set")
        assert_true(
            (not desc) or len(desc) <= 200, f"{pfx}: description <= 200 characters"
        )
        assert_true(
            bool(desc and runtime.NEG_TRIGGER_RE.search(desc)),
            f"{pfx}: description has a negative trigger",
        )
        assert_true(
            _cached_byte_length(sfile) <= 2500, f"{pfx}: SKILL.md <= 2,500 bytes"
        )
        assert_true(len(stext.splitlines()) <= 40, f"{pfx}: SKILL.md <= 40 lines")
        assert_true(
            not runtime.GENERIC_FORBIDDEN_RE.search(stext),
            f"{pfx}: no harness-specific terms",
        )
        _validate_md_links(sfile, stext, pfx, assert_true)
    return [d.name for d in skill_dirs]


def _validate_rules(dot_root, assert_true):
    print("\n== Rules ==")
    rule_files, err = load_dotagents_rule_files(dot_root)
    assert_true(not err, err or "Rule files resolve")
    always_on_bytes = 0
    for rfile in rule_files:
        pfx = f"Rule '{repo_rel(rfile)}'"
        rtext = _try_read_utf8(rfile, pfx, assert_true)
        if rtext is None:
            continue
        fm = parse_frontmatter(rtext)
        assert_true(fm is not None, f"{pfx}: has YAML frontmatter")
        trigger = get_frontmatter_value(fm, "trigger") if fm is not None else None
        if fm is not None:
            assert_true(
                trigger in runtime.VALID_TRIGGERS,
                f"{pfx}: trigger is valid",
            )
        assert_true(
            not runtime.GENERIC_FORBIDDEN_RE.search(rtext),
            f"{pfx}: no harness-specific terms",
        )
        assert_true(len(rtext.splitlines()) <= 25, f"{pfx}: <= 25 lines")
        rbytes = _cached_byte_length(rfile)
        assert_true(rbytes <= 1800, f"{pfx} <= 1,800 bytes")
        if trigger == "always_on":
            always_on_bytes += rbytes
    assert_true(
        always_on_bytes <= MAX_ALWAYS_ON_TOTAL_BYTES,
        f"Total always_on rules <= {MAX_ALWAYS_ON_TOTAL_BYTES:,} bytes ({always_on_bytes:,} bytes)",
    )


def _validate_dotagents_docs(dot_root, skill_names: list, assert_true):
    print("\n== dotagents docs ==")
    readme_md = dot_root / "README.md"
    assert_true(readme_md.is_file(), "dotagents/README.md exists")
    if readme_md.is_file():
        rtext = _try_read_utf8(readme_md, "dotagents/README.md", assert_true)
        if rtext is not None:
            for sname in skill_names:
                assert_true(
                    f"`{sname}`" in rtext,
                    f"dotagents/README.md documents skill '{sname}'",
                )
            for rm in runtime.README_SKILL_ROW_RE.finditer(rtext):
                assert_true(
                    rm.group(1) in skill_names,
                    f"dotagents/README.md skill row '{rm.group(1)}' matches an existing skill",
                )
            rule_files, _err = load_dotagents_rule_files(dot_root)
            for rfile in rule_files:
                rel = to_slash(rfile.relative_to(dot_root / ".agents"))
                assert_true(
                    rel in rtext,
                    f"dotagents/README.md documents {rel}",
                )


def _validate_doc_file(
    path, label: str, max_lines: int, assert_true, max_bytes: int = None
):
    assert_true(path.is_file(), f"{label} exists")
    if not path.is_file():
        return None
    text = _try_read_utf8(path, label, assert_true)
    if text is None:
        return None
    assert_true(len(text.splitlines()) <= max_lines, f"{label} <= {max_lines} lines")
    if max_bytes is not None:
        assert_true(
            _cached_byte_length(path) <= max_bytes,
            f"{label} <= {max_bytes:,} bytes",
        )
    _validate_md_links(path, text, label, assert_true)
    return text


def _validate_repo_docs_and_structure(assert_true):
    from .cli import _help_text

    print("\n== Docs & structure ==")
    repo_root = runtime.repo_root()
    readme_text = _validate_doc_file(
        repo_root / "README.md", "README.md", 80, assert_true
    )
    help_text = _help_text()
    known_flags = set(runtime.BOOL_FLAGS) | {"--modules"}
    doc_flags = dict.fromkeys(
        fm.group(1)
        for fm in re.finditer(
            r"\./setup\s+(--[a-z0-9-]+)", (readme_text or "") + "\n" + help_text
        )
    )
    for flag in doc_flags:
        assert_true(flag in known_flags, f"Documented flag '{flag}' is known to setup")
    for flag in sorted(f for f in runtime.BOOL_FLAGS if f.startswith("--")):
        assert_true(
            flag in (readme_text or "") or flag in help_text,
            f"{flag} is documented in README.md or --help",
        )
    _validate_doc_file(repo_root / "AGENTS.md", "AGENTS.md", 20, assert_true, 1500)

    for mod in runtime.modules():
        name = mod["name"]
        mod_dir = repo_root / name
        assert_true(mod_dir.is_dir(), f"{name}/ directory exists")
        if readme_text is not None:
            assert_true(
                f"`{name}`" in readme_text, f"README.md mentions module '{name}'"
            )
        _validate_doc_file(
            mod_dir / "AGENTS.md", f"{name}/AGENTS.md", 20, assert_true, 1500
        )
        _validate_doc_file(mod_dir / "README.md", f"{name}/README.md", 60, assert_true)

    gitattributes = repo_root / ".gitattributes"
    assert_true(gitattributes.is_file(), ".gitattributes exists")
    if gitattributes.is_file():
        ga_text = _try_read_utf8(gitattributes, ".gitattributes", assert_true)
        if ga_text is not None:
            for pattern in ("setup", "*.py", ".githooks/*", "*.sh"):
                assert_true(
                    re.search(
                        rf"(?m)^{re.escape(pattern)}\s+text\s+eol=lf\s*$", ga_text
                    )
                    is not None,
                    f".gitattributes defines eol=lf for '{pattern}'",
                )
