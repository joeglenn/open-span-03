"""Encryption of secrets at rest (stream URIs, webhook secrets) with a key from a file.

The key file holds one Fernet key (AES-128-CBC + HMAC-SHA256). It is created with
mode 0600 on first use and must be kept with the database backups: without it the
stored stream URIs cannot be read.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import stat
from concurrent.futures import Executor
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from openspan03.errors import ConfigError

KEY_FILE_MODE = 0o600

_log = logging.getLogger(__name__)


def load_or_create_key(path: Path) -> bytes:
    """Read the key from `path`; create it (mode 0600) if the file does not exist."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, KEY_FILE_MODE)
    except FileExistsError:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            _log.warning("key file %s has mode %04o; others can read it: chmod 600 it", path, mode)
        key = path.read_bytes().strip()
    else:
        key = Fernet.generate_key()
        with os.fdopen(fd, "wb") as fh:
            fh.write(key + b"\n")
            fh.flush()
            os.fsync(fh.fileno())  # the database will hold rows only this key can read
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)  # and the file's name, or a power cut leaves no key file
        finally:
            os.close(dir_fd)
    try:
        Fernet(key)
    except ValueError:
        raise ConfigError("OPENSPAN03_SECRET_KEY_FILE", "not a valid key") from None
    return key


class SecretBox:
    """Fernet encryption with a key given directly or read from a key file.

    With `key_file` the key is loaded by `await open()` in a worker thread (creating the
    file on first run), so the synchronous app factory does no file I/O on the event loop.
    `aencrypt`/`adecrypt` run Fernet in `executor` (the app's I/O pool once the app sets
    it; asyncio's default pool before that), for callers on the event loop.
    """

    def __init__(
        self, key: bytes | None = None, *, key_file: Path | None = None, executor: Executor | None = None
    ) -> None:
        if (key is None) == (key_file is None):
            raise ValueError("give either key or key_file")
        self.key_file = key_file
        self.executor = executor
        self._fernet = None if key is None else Fernet(key)

    async def open(self) -> None:
        if self._fernet is None and self.key_file is not None:
            self._fernet = Fernet(await asyncio.to_thread(_load_key_file, self.key_file))

    def _cipher(self) -> Fernet:
        if self._fernet is None:
            raise RuntimeError("SecretBox used before open()")
        return self._fernet

    def encrypt(self, plaintext: str) -> str:
        return self._cipher().encrypt(plaintext.encode()).decode("ascii")

    def decrypt(self, token: str) -> str:
        try:
            return self._cipher().decrypt(token.encode("ascii")).decode()
        except InvalidToken:
            raise ConfigError(
                "OPENSPAN03_SECRET_KEY_FILE", "cannot decrypt a stored secret (wrong key?)"
            ) from None

    async def aencrypt(self, plaintext: str) -> str:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.executor, functools.partial(self.encrypt, plaintext))

    async def adecrypt(self, token: str) -> str:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.executor, functools.partial(self.decrypt, token))


def _load_key_file(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    return load_or_create_key(path)
