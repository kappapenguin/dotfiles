"""Managed file sync helpers returning status rows."""

import json
import os
import stat

from . import runtime
from .bytesio import (
    _is_sensitive_config_name,
    _prune_old_backups,
    backup_file_copy,
    has_any_bom_bytes,
    write_utf8_no_bom,
)
from .jsonc import _json_equal


def _row(component: str, target, status: str, detail: str):
    """Build a table row: (component, target path, [STATUS], detail)."""
    return (component, str(target), status, detail)


def _write_managed_file(
    component: str,
    path,
    exists: bool,
    text: str,
    create_detail: str,
    update_detail: str,
    error_prefix: str,
    backup: bool = True,
):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        bak_path = backup_file_copy(path) if (backup and exists) else None
        write_utf8_no_bom(path, text)
        if backup:
            _prune_old_backups(path, runtime.MAX_FILE_BACKUPS)
        detail = (
            f"{update_detail} ({bak_path.name})"
            if bak_path is not None
            else create_detail
        )
        return _row(component, path, "[UPDATED]", detail)
    except Exception as exc:
        return _row(component, path, "[ERROR]", f"{error_prefix}: {exc}")


def _check_sync_file_status(
    component: str,
    path,
    exists: bool,
    has_bom_flag: bool,
    matches: bool,
    check_only: bool,
    ok_detail: str,
    has_cr: bool = False,
):
    if exists:
        if (not has_bom_flag) and (not has_cr) and matches:
            return _row(component, path, "[OK]", ok_detail)
        if check_only:
            if has_bom_flag:
                detail = "Unexpected BOM"
            elif has_cr:
                detail = "Unexpected CR line endings"
            else:
                detail = "Content differs"
            return _row(component, path, "[PENDING]", detail)
    elif check_only:
        return _row(component, path, "[PENDING]", "File missing")
    return None


def _tighten_json_permissions(component: str, path, check_only: bool, row):
    if (
        runtime.is_windows()
        or (not _is_sensitive_config_name(path.name))
        or row[2] != "[OK]"
    ):
        return row
    try:
        existing_mode = stat.S_IMODE(os.stat(path).st_mode)
        target_mode = runtime.core()._target_file_mode(path, existing_mode)
        if existing_mode == target_mode:
            return row
        if check_only:
            return _row(
                component,
                path,
                "[PENDING]",
                f"Would tighten permissions to {target_mode:04o}",
            )
        os.chmod(path, target_mode)
        return _row(
            component,
            path,
            "[UPDATED]",
            f"Permissions tightened to {target_mode:04o}",
        )
    except OSError as exc:
        return _row(
            component,
            path,
            "[ERROR]",
            f"Failed to set permissions: {exc}",
        )


def sync_json_object(
    component: str,
    path,
    desired: dict,
    state: dict,
    check_only: bool,
    ok_detail: str = "Content matches",
    create_detail: str = "Written (UTF-8, no BOM)",
    update_detail: str = "Written (UTF-8, no BOM)",
    require_lf: bool = False,
):
    if state["error"]:
        return _row(
            component,
            path,
            "[ERROR]",
            f"Cannot parse existing JSON: {state['error']}",
        )
    exists = state["exists"]
    row = _check_sync_file_status(
        component,
        path,
        exists,
        state["has_bom"],
        (not state.get("is_empty")) and _json_equal(state["obj"], desired),
        check_only,
        ok_detail,
        has_cr=require_lf and bool(state.get("has_cr")),
    )
    if row is not None:
        row = _tighten_json_permissions(component, path, check_only, row)
        if not check_only:
            _prune_old_backups(path, runtime.MAX_FILE_BACKUPS)
        return row

    try:
        text = json.dumps(desired, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    except Exception as exc:
        return _row(component, path, "[ERROR]", f"Failed to write JSON: {exc}")
    return _write_managed_file(
        component,
        path,
        exists,
        text,
        create_detail,
        update_detail,
        "Failed to write JSON",
    )


def sync_text_file(
    component: str,
    path,
    desired_text: str,
    check_only: bool,
    ok_detail: str = "Content matches",
    create_detail: str = "Written (UTF-8, no BOM)",
    update_detail: str = "Written (UTF-8, no BOM)",
    backup: bool = True,
):
    exists = path.is_file()
    if exists:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            return _row(component, path, "[ERROR]", f"Cannot read existing file: {exc}")
        row = _check_sync_file_status(
            component,
            path,
            True,
            has_any_bom_bytes(raw),
            raw == desired_text.encode("utf-8"),
            check_only,
            ok_detail,
            has_cr=b"\r" in raw,
        )
        if row is not None:
            if not check_only and backup:
                _prune_old_backups(path, runtime.MAX_FILE_BACKUPS)
            return row

    elif check_only:
        return _row(component, path, "[PENDING]", "File missing")

    return _write_managed_file(
        component,
        path,
        exists,
        desired_text,
        create_detail,
        update_detail,
        "Failed to write file",
        backup=backup,
    )
