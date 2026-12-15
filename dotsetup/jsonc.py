"""JSONC normalization and JSON state helpers."""

import json
import os
import stat

from . import runtime
from .bytesio import _is_sensitive_config_name, has_bom_bytes


def _json_equal(a, b) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    return a == b


def remove_jsonc_extras(text: str) -> str:
    text = text.lstrip("\ufeff")
    if not text.strip():
        return ""
    no_comments = runtime.JSONC_COMMENT_RE.sub(lambda m: m.group(1) or "", text)
    return runtime.JSONC_COMMA_RE.sub(
        lambda m: m.group(1) if m.group(1) is not None else m.group(2), no_comments
    )


def _parse_json_object_bytes(raw: bytes):
    cleaned = remove_jsonc_extras(raw.decode("utf-8-sig"))
    parsed = json.loads(cleaned) if cleaned.strip() else {}
    parsed = {} if parsed is None else parsed
    if not isinstance(parsed, dict):
        raise ValueError("Top-level JSON value must be an object")
    return parsed


def _json_object_from_raw(raw: bytes):
    return _parse_json_object_bytes(raw)


def get_json_state(path) -> dict:
    state = {"exists": False, "has_bom": False, "obj": None, "error": ""}
    if not path.is_file():
        return state
    state["exists"] = True
    try:
        raw = path.read_bytes()
        state["has_bom"] = has_bom_bytes(raw)
        state["obj"] = _parse_json_object_bytes(raw)
    except Exception as exc:
        state["error"] = str(exc)
    return state


def _load_validated_json_object(
    path, label: str, assert_true, check_permissions: bool = False
):
    if not path.is_file():
        assert_true(False, f"{label} exists")
        return None
    try:
        raw = path.read_bytes()
    except OSError as exc:
        assert_true(False, f"{label} is readable: {exc}")
        return None
    assert_true(not has_bom_bytes(raw), f"{label} has no BOM")
    if (
        check_permissions
        and (not runtime.is_windows())
        and _is_sensitive_config_name(path.name)
    ):
        mode = stat.S_IMODE(os.stat(path).st_mode)
        assert_true(
            (mode & 0o077) == 0,
            f"{label} has restrictive permissions ({mode:04o})",
        )
    try:
        obj = _parse_json_object_bytes(raw)
    except Exception:
        assert_true(False, f"{label} parses cleanly")
        return None
    assert_true(True, f"{label} parses cleanly")
    return obj
