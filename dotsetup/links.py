"""Cross-platform directory link / junction helpers."""

import errno
import os
import stat

from . import runtime
from .bytesio import _next_backup_path
from .paths import strip_win_prefix
from .sync import _row


def is_link_or_junction(path) -> bool:
    if os.path.islink(path):
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if is_junc is not None:
        try:
            if is_junc(path):
                return True
        except OSError:
            pass
    if not runtime.is_windows():
        return False
    try:
        st = os.lstat(path)
        tag = getattr(st, "st_reparse_tag", 0)
        return tag in (
            getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
            getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
        )
    except OSError:
        return False


def get_link_target_normalized(path) -> str:
    try:
        raw = strip_win_prefix(os.readlink(path))
    except OSError:
        return ""
    if not os.path.isabs(raw):
        raw = os.path.join(str(path.parent), raw)
    return runtime.core().normalize_path(raw)


def link_points_to(link_path, target_path, expected_normalized: str = None) -> bool:
    if link_path is None or not os.path.lexists(link_path):
        return False
    if not runtime.core().is_link_or_junction(link_path):
        return False
    expected = (
        expected_normalized
        if expected_normalized is not None
        else runtime.core().normalize_path(target_path)
    )
    return runtime.core().get_link_target_normalized(link_path) == expected


def create_dir_link(target, link_path):
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if runtime.is_windows():
        import _winapi

        had_path = os.path.lexists(link_path)
        try:
            _winapi.CreateJunction(str(target), str(link_path))
        except OSError as j_exc:
            if (
                (not had_path)
                and os.path.lexists(link_path)
                and not is_link_or_junction(link_path)
            ):
                try:
                    os.rmdir(link_path)
                except OSError:
                    pass
            try:
                os.symlink(str(target), str(link_path), target_is_directory=True)
            except OSError as sym_exc:
                raise j_exc from sym_exc
    else:
        os.symlink(str(target), str(link_path))


def remove_link(link_path):
    if runtime.is_windows():
        try:
            os.rmdir(link_path)
        except OSError:
            os.unlink(link_path)
    else:
        os.unlink(link_path)


def backup_real_path(link_path):
    bak = _next_backup_path(link_path)
    try:
        os.rename(link_path, bak)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            runtime.shutil_mod().move(str(link_path), str(bak))
        else:
            raise
    return bak


def _sync_missing_link(component: str, link_path, target_path, kind: str, check_only):
    if check_only:
        return _row(component, link_path, "[PENDING]", f"{kind} missing")
    try:
        runtime.core().create_dir_link(target_path, link_path)
        return _row(component, link_path, "[UPDATED]", f"{kind} -> {target_path}")
    except OSError as exc:
        return _row(
            component,
            link_path,
            "[ERROR]",
            f"Failed to create {kind.lower()}: {exc}",
        )


def _create_link_backing_up_path(component: str, link_path, target_path, kind: str):
    bak_path = None
    try:
        bak_path = backup_real_path(link_path)
        runtime.core().create_dir_link(target_path, link_path)
        return _row(
            component,
            link_path,
            "[UPDATED]",
            f"Backed up to {bak_path}; {kind} -> {target_path}",
        )
    except OSError as exc:
        if (
            bak_path is not None
            and os.path.lexists(bak_path)
            and not os.path.lexists(link_path)
        ):
            try:
                os.rename(bak_path, link_path)
                return _row(
                    component,
                    link_path,
                    "[ERROR]",
                    f"Failed to create {kind.lower()} (original restored): {exc}",
                )
            except OSError as rb_exc:
                return _row(
                    component,
                    link_path,
                    "[ERROR]",
                    f"Failed to create {kind.lower()} and rollback failed (backup remains at {bak_path}): {exc}; rollback: {rb_exc}",
                )
        return _row(
            component,
            link_path,
            "[ERROR]",
            f"Failed to back up and create {kind.lower()} (close any open terminal/editor using it): {exc}",
        )


def _restore_raw_link(old_raw: str, link_path):
    if runtime.is_windows():
        old_clean = strip_win_prefix(old_raw)
        old_path = type(link_path)(old_clean)
        if not old_path.is_absolute():
            old_path = (link_path.parent / old_clean).resolve()
        runtime.core().create_dir_link(old_path, link_path)
    else:
        os.symlink(old_raw, str(link_path))


def _replace_link_target(component: str, link_path, target_path, kind: str):
    try:
        old_raw = os.readlink(link_path)
    except OSError:
        old_raw = ""
    try:
        runtime.core().remove_link(link_path)
        runtime.core().create_dir_link(target_path, link_path)
        return _row(component, link_path, "[UPDATED]", f"{kind} -> {target_path}")
    except OSError as exc:
        if old_raw and not os.path.lexists(link_path):
            try:
                _restore_raw_link(old_raw, link_path)
                return _row(
                    component,
                    link_path,
                    "[ERROR]",
                    f"Failed to replace {kind.lower()} (original link restored): {exc}",
                )
            except OSError as rb_exc:
                return _row(
                    component,
                    link_path,
                    "[ERROR]",
                    f"Failed to replace {kind.lower()} and rollback failed: {exc}; rollback: {rb_exc}",
                )
        return _row(
            component,
            link_path,
            "[ERROR]",
            f"Failed to replace {kind.lower()}: {exc}",
        )


def sync_link(component: str, link_path, target_path, check_only: bool):
    kind = "Junction" if runtime.is_windows() else "Symlink"
    if not target_path.is_dir():
        return _row(component, link_path, "[ERROR]", f"Source missing: {target_path}")
    expected = runtime.core().normalize_path(target_path)

    if not os.path.lexists(link_path):
        return _sync_missing_link(component, link_path, target_path, kind, check_only)

    if not runtime.core().is_link_or_junction(link_path):
        if check_only:
            return _row(
                component,
                link_path,
                "[PENDING]",
                "Real directory/file exists; will back up to *.bak.<timestamp> and link",
            )
        return _create_link_backing_up_path(component, link_path, target_path, kind)

    current = runtime.core().get_link_target_normalized(link_path)
    if current == expected:
        return _row(component, link_path, "[OK]", f"{kind} points to target")
    if check_only:
        return _row(
            component,
            link_path,
            "[PENDING]",
            f"{kind} points elsewhere: {current}"
            if current
            else f"{kind} points elsewhere",
        )
    return _replace_link_target(component, link_path, target_path, kind)
