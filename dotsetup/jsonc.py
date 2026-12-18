"""JSONC normalization and JSON state helpers."""

import json
import os
import stat

from . import runtime
from .bytesio import _is_sensitive_config_name, has_any_bom_bytes


def _reject_json_constant(token: str):
    raise ValueError(f"Non-standard JSON constant: {token}")


def strict_json_loads(text: str):
    return json.loads(text, parse_constant=_reject_json_constant)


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
    no_comments = runtime.JSONC_COMMENT_RE.sub(
        lambda m: m.group(1) if m.group(1) is not None else " ", text
    )
    return runtime.JSONC_COMMA_RE.sub(
        lambda m: m.group(1) if m.group(1) is not None else m.group(2), no_comments
    )


def _parse_json_object_bytes(raw: bytes, allow_jsonc: bool = False):
    text = raw.decode("utf-8-sig")
    cleaned = remove_jsonc_extras(text) if allow_jsonc else text
    parsed = strict_json_loads(cleaned) if cleaned.strip() else {}
    if parsed is None or not isinstance(parsed, dict):
        raise ValueError("Top-level JSON value must be an object")
    return parsed


def get_json_state(path, allow_jsonc: bool = None) -> dict:
    if allow_jsonc is None:
        allow_jsonc = path.suffix.lower() == ".jsonc"
    state = {
        "exists": False,
        "has_bom": False,
        "has_cr": False,
        "is_empty": False,
        "obj": None,
        "error": "",
    }
    if not path.is_file():
        return state
    state["exists"] = True
    try:
        raw = path.read_bytes()
        state["has_bom"] = has_any_bom_bytes(raw)
        state["has_cr"] = b"\r" in raw
        text = raw.decode("utf-8-sig")
        cleaned = remove_jsonc_extras(text) if allow_jsonc else text
        state["is_empty"] = not cleaned.strip()
        state["obj"] = _parse_json_object_bytes(raw, allow_jsonc=allow_jsonc)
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
    assert_true(not has_any_bom_bytes(raw), f"{label} has no BOM")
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
    allow_jsonc = path.suffix.lower() == ".jsonc"
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = None
    if text is not None:
        cleaned = remove_jsonc_extras(text) if allow_jsonc else text
        if not cleaned.strip():
            assert_true(False, f"{label} is not empty")
            return None
    try:
        obj = _parse_json_object_bytes(raw, allow_jsonc=allow_jsonc)
    except Exception:
        assert_true(False, f"{label} parses cleanly")
        return None
    assert_true(True, f"{label} parses cleanly")
    return obj
