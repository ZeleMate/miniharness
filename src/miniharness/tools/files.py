"""File tools confined to a workspace directory."""

import codecs
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from miniharness.storage import write_atomic
from miniharness.tools.base import Tool, ToolResult

MAX_READ_CHARS = 20_000  # keep one read from flooding the context window
MAX_UNDO_BYTES = 10_000_000  # an overwrite keeps the old content in memory for undo

# A workspace can be a real project folder. Credentials there must not reach the
# provider, and a write to `.git` (hooks, config) can run code later (D240).
_PROTECTED_NAMES = {
    ".git",
    ".ssh",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
}
_PROTECTED_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".ppk")
_SSH_KEY = re.compile(r"id_(rsa|dsa|ecdsa|ed25519)(_sk)?")
# .env, .env-prod, prod.env.local, .envrc, .envs/
_ENV_FILE = re.compile(r".*\.env(?![a-z])|\.env(rc|s|local|dev|prod)")


def resolve_in_workspace(workspace: Path, path: str) -> Path:
    """Resolve `path` inside `workspace`, rejecting anything that escapes it.

    resolve() follows symlinks and `..`, so both "../../etc/passwd" and a
    symlink pointing outside the workspace are caught. Absolute paths are
    rejected too, because `workspace / "/etc"` is just "/etc".
    """
    root = workspace.resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        raise PermissionError(f"Path {path!r} is outside the workspace")
    # Both names, because either can be a symlink to the other
    if _is_protected(Path(path)) or _is_protected(target.relative_to(root)):
        raise PermissionError(
            f"Path {path!r} is protected: it can hold credentials or run code"
        )
    return target


def _is_protected(relative: Path) -> bool:
    # Every part, because a folder can be named `.env` too.
    # casefold: on macOS and Windows, ".ENV" opens ".env"
    return any(_is_protected_name(part.casefold()) for part in relative.parts)


def _is_protected_name(name: str) -> bool:
    return (
        name in _PROTECTED_NAMES
        or (_ENV_FILE.match(name) is not None and name != ".env.example")
        or name.endswith(_PROTECTED_SUFFIXES)
        or _SSH_KEY.fullmatch(name) is not None
    )


def _read_bytes(target: Path, limit: int) -> tuple[bytes, int]:
    """Up to `limit` bytes of a regular file, and the file's full size.

    `target` is already resolved, so a symlink there now was swapped in since the
    check: O_NOFOLLOW refuses it. O_NONBLOCK keeps a named pipe from hanging the run.
    """
    extra = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with open(target, "rb", opener=lambda p, flags: os.open(p, flags | extra)) as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise PermissionError(f"{target.name} is not a regular file")
        return f.read(limit), info.st_size


class ReadFile(Tool):
    name = "read_file"
    description = "Read a UTF-8 text file from the workspace."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the workspace"}
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, path: str) -> ToolResult:
        # UTF-8 needs at most 4 bytes per character, so a cut file always yields at least
        # one character too many, which is what adds the note below
        limit = (MAX_READ_CHARS + 1) * 4
        data, size = _read_bytes(resolve_in_workspace(self.workspace, path), limit)
        # A cut can fall inside a character: only the end of the file must be complete
        text = codecs.getincrementaldecoder("utf-8")().decode(
            data, final=len(data) < limit
        )
        if len(text) > MAX_READ_CHARS:
            text = text[:MAX_READ_CHARS] + f"\n[truncated: file is {size} bytes]"
        return ToolResult(text)


@dataclass
class _WriteUndo:
    target: Path
    previous: bytes | None  # None means the file did not exist
    written: bytes


class WriteFile(Tool):
    name = "write_file"
    description = "Create or overwrite a UTF-8 text file in the workspace."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the workspace"},
            "content": {"type": "string"},
        },
        "required": ["path", "content"],
        "additionalProperties": False,
    }
    side_effects = True
    reversible = True

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, path: str, content: str) -> ToolResult:
        target = resolve_in_workspace(self.workspace, path)
        data = content.encode("utf-8")  # before touching the file: this can fail
        previous = _previous(target) if target.exists() else None
        target.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(target, data, mode=0o666, keep_mode=True)  # 0o666: umask applies
        verb = "Overwrote" if previous is not None else "Created"
        return ToolResult(
            f"{verb} {path} ({len(content)} characters)",
            _WriteUndo(target, previous, data),
        )

    def undo(self, undo_info: _WriteUndo) -> None:
        target = undo_info.target
        # Someone changed the file after us, or put a symlink in its path: restoring
        # would destroy their edit, or write outside the workspace
        if target.resolve() != target or not target.exists():
            unchanged = False
        else:
            # One byte more than we wrote is enough to notice an appended edit
            current, _ = _read_bytes(target, len(undo_info.written) + 1)
            unchanged = current == undo_info.written
        if not unchanged:
            raise RuntimeError(
                f"{target.name} changed since it was written; not undoing"
            )
        if undo_info.previous is None:
            target.unlink()
        else:
            write_atomic(target, undo_info.previous, keep_mode=True)


def _previous(target: Path) -> bytes:
    """What an overwrite must keep so undo can restore it exactly."""
    if not os.access(target, os.W_OK):  # replacing a file doesn't check this by itself
        raise PermissionError(f"{target.name} is read-only")
    if not os.access(target.parent, os.W_OK):  # an atomic write needs a file next to it
        raise PermissionError(f"the folder of {target.name} is read-only")
    previous, size = _read_bytes(target, MAX_UNDO_BYTES + 1)
    if len(previous) > MAX_UNDO_BYTES:
        raise ValueError(f"{target.name} is too large to overwrite ({size} bytes)")
    previous.decode("utf-8")  # refuse to replace a binary file with text
    return previous
