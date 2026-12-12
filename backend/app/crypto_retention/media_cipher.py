"""Magazyn mediów z niezależnie uwierzytelnianymi blokami AES-256-GCM."""

import os
import secrets
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag

from app.config import settings
from app.crypto_retention.cipher import CiphertextError, _get_cipher

MAGIC = b"PMEDIA\x01"
BLOCK_SIZE = 1024 * 1024
NONCE_SIZE = 12
TAG_SIZE = 16
HEADER_SIZE = len(MAGIC) + 16 + 8


def _context(key: str, header: bytes, index: int) -> bytes:
    return b"media-file\0" + key.encode() + b"\0" + header + index.to_bytes(8, "big")


def seal_media(source: Path, destination: Path, storage_key: str) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary_name = tempfile.mkstemp(prefix=".seal-", dir=destination.parent)
    temporary = Path(temporary_name)
    cipher = _get_cipher()
    try:
        with os.fdopen(fd, "wb") as output, source.open("rb") as original:
            size = os.fstat(original.fileno()).st_size
            header = MAGIC + secrets.token_bytes(16) + size.to_bytes(8, "big")
            output.write(header)
            nonce = secrets.token_bytes(NONCE_SIZE)
            output.write(
                nonce + cipher.encrypt(nonce, b"", _context(storage_key, header, 0))
            )
            for index, offset in enumerate(range(0, size, BLOCK_SIZE), 1):
                length = min(BLOCK_SIZE, size - offset)
                plaintext = original.read(length)
                if len(plaintext) != length:
                    raise OSError("Plik wejściowy zmienił rozmiar podczas zapisu.")
                nonce = secrets.token_bytes(NONCE_SIZE)
                output.write(
                    nonce
                    + cipher.encrypt(
                        nonce, plaintext, _context(storage_key, header, index)
                    )
                )
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _open_block(source: BinaryIO, length: int, context: bytes) -> bytes:
    payload = source.read(NONCE_SIZE + length + TAG_SIZE)
    if len(payload) != NONCE_SIZE + length + TAG_SIZE:
        raise CiphertextError("Zaszyfrowany plik jest niekompletny.")
    try:
        return _get_cipher().decrypt(
            payload[:NONCE_SIZE], payload[NONCE_SIZE:], context
        )
    except InvalidTag as error:
        raise CiphertextError("Szyfrogram nie przeszedł uwierzytelnienia.") from error


def read_header(source: BinaryIO, storage_key: str) -> tuple[bytes, int]:
    header = source.read(HEADER_SIZE)
    if not header.startswith(MAGIC) or len(header) != HEADER_SIZE:
        raise CiphertextError("Nieobsługiwany format magazynu mediów.")
    _open_block(source, 0, _context(storage_key, header, 0))
    size = int.from_bytes(header[-8:], "big")
    blocks = (size + BLOCK_SIZE - 1) // BLOCK_SIZE
    if os.fstat(source.fileno()).st_size != HEADER_SIZE + size + (blocks + 1) * (
        NONCE_SIZE + TAG_SIZE
    ):
        raise CiphertextError("Zaszyfrowany plik ma nieprawidłowy rozmiar.")
    return header, size


def clear_blocks(
    source: BinaryIO, storage_key: str, header: bytes, size: int
) -> Iterator[bytes]:
    for index, offset in enumerate(range(0, size, BLOCK_SIZE), 1):
        yield _open_block(
            source, min(BLOCK_SIZE, size - offset), _context(storage_key, header, index)
        )


def materialize_media(source: Path, storage_key: str, destination: Path) -> None:
    with source.open("rb") as encoded, destination.open("xb") as output:
        header, size = read_header(encoded, storage_key)
        for block in clear_blocks(encoded, storage_key, header, size):
            output.write(block)


@contextmanager
def working_directory() -> Iterator[Path]:
    parent = settings.media_work_root
    if parent is not None:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        dir=parent, prefix="pseudonimizacja-"
    ) as directory:
        yield Path(directory)
