"""Local attachment checks before a live run or send, ported from
validateSendFiles and inspectSendFile in pkg/obey/send.go.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Sequence

MAX_SEND_BYTES = 6 << 20
MAX_INLINE_FILE_BYTES = 3 << 20
MAX_IMAGE_FILE_BYTES = 10 << 20
MAX_PDF_FILE_BYTES = 20 << 20
MAX_SEND_FILES = 8


class InvalidInput(ValueError):
    pass


def _inspect(fd: int) -> int:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise InvalidInput("attachment is not a regular file")
    if info.st_size > MAX_PDF_FILE_BYTES:
        raise InvalidInput("attachment exceeds 20 MiB upload limit")
    header = os.read(fd, 8)
    limit = MAX_IMAGE_FILE_BYTES
    if header[:8] == b"\x89PNG\r\n\x1a\n" or header[:3] == b"\xff\xd8\xff":
        pass
    elif header[:4] == b"%PDF":
        limit = MAX_PDF_FILE_BYTES
    else:
        raise InvalidInput("attachment must be PNG, JPEG or PDF")
    if info.st_size > limit:
        raise InvalidInput("attachment exceeds MIME-specific upload limit")
    return info.st_size


def validate_send_files(prompt: bytes, files: Sequence[str], cwd: str | None) -> None:
    """Raise InvalidInput when the prompt and attachments exceed daemon limits."""
    if len(prompt) > MAX_SEND_BYTES:
        raise InvalidInput("text exceeds 6 MiB daemon limit")
    if len(files) > MAX_SEND_FILES:
        raise InvalidInput("at most 8 attachments are supported")
    combined = len(prompt)
    for path in files:
        resolved = path
        if not os.path.isabs(path) and cwd:
            resolved = os.path.join(cwd, path)
        try:
            info = os.stat(resolved)
        except OSError as exc:
            raise InvalidInput(f"stat attachment {path!r}: {exc}") from exc
        if not stat.S_ISREG(info.st_mode):
            raise InvalidInput(f"attachment {path!r} is not a regular file")
        try:
            fd = os.open(resolved, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        except OSError as exc:
            raise InvalidInput(f"open attachment {path!r}: {exc}") from exc
        try:
            size = _inspect(fd)
        except OSError as exc:
            raise InvalidInput(f"validate attachment {path!r}: {exc}") from exc
        except InvalidInput as exc:
            raise InvalidInput(f"validate attachment {path!r}: {exc}") from exc
        finally:
            os.close(fd)
        if size <= MAX_INLINE_FILE_BYTES:
            combined += size
        if combined > MAX_SEND_BYTES:
            raise InvalidInput("text and inline attachments exceed 6 MiB daemon limit")
