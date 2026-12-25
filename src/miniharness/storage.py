"""Writing files safely: all or nothing, and private unless told otherwise."""

import os
import secrets
import shutil
from pathlib import Path

PRIVATE = 0o600  # prompts and tool output are nobody else's business


def write_atomic(
    path: Path, data: bytes, mode: int = PRIVATE, keep_mode: bool = False
) -> None:
    """Replace `path` with `data` in one step: a failure leaves the old file untouched.

    The temporary file has an unpredictable name and is created exclusively, so a
    symlink planted in its place can't redirect the write. `keep_mode` copies the
    permissions and group of the file being replaced, and its owner if it may.
    """
    tmp = path.with_name(f".{secrets.token_hex(8)}.tmp")
    keep_mode = keep_mode and path.exists()
    if keep_mode:
        mode = PRIVATE  # until the copy below: the old file may have been private too
    try:
        with open(tmp, "xb", opener=lambda p, flags: os.open(p, flags, mode)) as f:
            f.write(data)
        if keep_mode:
            _keep_owner(tmp, path.stat())
            shutil.copymode(path, tmp)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _keep_owner(tmp: Path, old: os.stat_result) -> None:
    new = tmp.stat()
    if (new.st_uid, new.st_gid) == (old.st_uid, old.st_gid):
        return  # always so on Windows, which has no os.chown
    try:
        os.chown(tmp, old.st_uid, old.st_gid)
    except PermissionError:
        # Only root can give a file away. Without its group, though, others who share the
        # file would be locked out, so if that can't be kept either, the write fails
        if new.st_gid != old.st_gid:
            os.chown(tmp, -1, old.st_gid)


def append_private(path: Path, text: str) -> None:
    """Append to `path`, creating it readable by its owner only."""
    with open(
        path,
        "a",
        encoding="utf-8",
        opener=lambda p, flags: os.open(p, flags, PRIVATE),
    ) as f:
        f.write(text)
