"""Encoding, file mode, backup, and cached byte helpers."""

import datetime
import os
import re
import stat
import tempfile

from . import runtime


def _read_cached_bytes(path, raw_cache):
    if raw_cache is None:
        return path.read_bytes()
    data = raw_cache.get(path)
    if data is None:
        data = path.read_bytes()
        raw_cache[path] = data
    return data


UTF32_BOM_BYTES = (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")
UTF16_BOM_BYTES = (b"\xff\xfe", b"\xfe\xff")
WIDE_BOM_BYTES = UTF32_BOM_BYTES + UTF16_BOM_BYTES


def has_bom_bytes(raw: bytes) -> bool:
    return raw.startswith(runtime.BOM_BYTES)


def has_wide_bom_bytes(raw: bytes) -> bool:
    return raw.startswith(WIDE_BOM_BYTES)


def has_any_bom_bytes(raw: bytes) -> bool:
    return raw.startswith((runtime.BOM_BYTES, *WIDE_BOM_BYTES))


def has_bom(path) -> bool:
    try:
        cache = runtime.validation_cache()
        raw_cache = cache["raw"] if cache is not None else None
        return has_any_bom_bytes(_read_cached_bytes(path, raw_cache))
    except OSError:
        return False


def _is_crlf(raw: bytes) -> bool:
    if b"\r\n" not in raw:
        return False
    stripped = raw.replace(b"\r\n", b"")
    return b"\r" not in stripped and b"\n" not in stripped


def _assert_utf8_no_bom_lf(
    raw: bytes,
    assert_true,
    encoding_msg: str,
    lf_msg: str,
    require_utf8: bool = True,
):
    valid = not has_any_bom_bytes(raw)
    if valid and require_utf8:
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            valid = False
    assert_true(valid, encoding_msg)
    assert_true(b"\r" not in raw, lf_msg)


def read_utf8(path) -> str:
    cache = runtime.validation_cache()
    if cache is None:
        with open(path, "r", encoding="utf-8-sig") as f:
            return f.read()
    cached_text = cache["text"].get(path)
    if cached_text is not None:
        return cached_text
    raw = _read_cached_bytes(path, cache["raw"])
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    cache["text"][path] = text
    return text


def _read_checked_text(path, label: str, assert_true, require_utf8: bool = True):
    try:
        raw = path.read_bytes()
    except OSError as exc:
        assert_true(False, f"{label} is readable: {exc}")
        return None
    _assert_utf8_no_bom_lf(
        raw,
        assert_true,
        f"{label} has no BOM",
        f"{label} uses LF line endings",
        require_utf8=False,
    )
    if not require_utf8:
        return raw.decode("utf-8", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        assert_true(False, f"{label} is valid UTF-8: {exc}")
        return None


def _is_sensitive_config_name(name: str) -> bool:
    return name.startswith("opencode.") or name in (
        "settings.json",
        "mcp_config.json",
    )


def _current_umask() -> int:
    umask = os.umask(0)
    os.umask(umask)
    return umask


def _target_file_mode(path, existing_mode, orig_path=None):
    if _is_sensitive_config_name(path.name) or (
        orig_path is not None and _is_sensitive_config_name(orig_path.name)
    ):
        return (
            ((existing_mode & 0o600) or 0o600) if existing_mode is not None else 0o600
        )
    if existing_mode is None:
        return 0o666 & ~_current_umask()
    return existing_mode


def write_bytes_atomic(
    path, data: bytes, mode: int = None, follow_symlinks: bool = True
):
    orig_path = path
    if follow_symlinks and os.path.islink(path) and os.path.exists(path):
        path = type(path)(os.path.realpath(path))
    existing_mode = None
    if (
        (not runtime.is_windows())
        and os.path.exists(path)
        and (follow_symlinks or not os.path.islink(path))
    ):
        existing_mode = stat.S_IMODE(os.stat(path).st_mode)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = f.name
            f.write(data)
        if not runtime.is_windows():
            mode_fn = getattr(
                runtime.core_or_none(), "_target_file_mode", _target_file_mode
            )
            target_mode = (
                mode
                if mode is not None
                else mode_fn(path, existing_mode, orig_path=orig_path)
            )
            if target_mode is not None:
                os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None and os.path.lexists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def write_utf8_no_bom(path, text: str):
    write_bytes_atomic(
        path, text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    )


def _iter_backup_paths(path):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    yield type(path)(f"{path}.bak.{stamp}")
    for suffix in range(1, runtime.BACKUP_SEQ_LIMIT + 1):
        yield type(path)(f"{path}.bak.{stamp}-{suffix}")


def _next_backup_path(path):
    for bak in _iter_backup_paths(path):
        if not os.path.lexists(bak):
            return bak
    raise OSError(f"Too many backups for {path}")


def _backup_sort_key(path):
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    m = re.search(r"-(\d+)$", path.name)
    suffix = int(m.group(1)) if m else 0
    return (mtime, suffix, path.name)


def _prune_old_backups(path, keep: int):
    backups = [p for p in path.parent.glob(f"{path.name}.bak.*") if p.is_file()]
    for old in sorted(backups, key=_backup_sort_key, reverse=True)[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def _reserve_backup_path(path, mode: int):
    for candidate in _iter_backup_paths(path):
        try:
            fd = os.open(str(candidate), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            return candidate, fd
        except FileExistsError:
            continue
    raise OSError(f"Too many backups for {path}")


def backup_file_copy(path):
    if not runtime.is_windows():
        real_path = type(path)(os.path.realpath(path))
        mode_fn = getattr(
            runtime.core_or_none(), "_target_file_mode", _target_file_mode
        )
        mode = mode_fn(
            real_path,
            stat.S_IMODE(os.stat(path).st_mode),
            orig_path=path,
        )
    else:
        mode = 0o666
    bak, fd = _reserve_backup_path(path, mode)
    try:
        with os.fdopen(fd, "wb") as dst:
            with open(path, "rb") as src:
                runtime.shutil_mod().copyfileobj(src, dst)
        if not runtime.is_windows():
            os.chmod(bak, mode)
    except Exception:
        try:
            os.unlink(bak)
        except OSError:
            pass
        raise
    return bak


def _cached_byte_length(path) -> int:
    cache = runtime.validation_cache()
    if cache is not None:
        return len(_read_cached_bytes(path, cache["raw"]))
    return path.stat().st_size
