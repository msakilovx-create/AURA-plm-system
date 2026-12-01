"""Compact, authenticated workspace snapshots and streaming legacy migration."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import zlib
from decimal import Decimal

from .auth import _keystream

MAGIC = b"AURAZIP1"
BLOCK = 1024 * 1024
LEGACY_STREAM_THRESHOLD = 64 * BLOCK


class SnapshotNumberOverflow(ValueError):
    pass


def _xor(key, iv, data, offset):
    mask = _keystream(key, iv, len(data), offset // 32)
    value = int.from_bytes(data, "little") ^ int.from_bytes(mask, "little")
    return value.to_bytes(len(data), "little")


def write_snapshot(stream, doc, username, key):
    """Compress the JSON before encrypting it. Only ciphertext reaches disk."""
    header = MAGIC + b"\n" + username.encode("utf-8") + b"\n"
    iv = os.urandom(16)
    digest = hmac.new(key, header + iv, hashlib.sha256)
    stream.write(header + iv)
    tag_offset = stream.tell()
    stream.write(bytes(digest.digest_size))
    compressor = zlib.compressobj(level=1)
    buffer = bytearray()
    offset = 0

    def write_block(block):
        nonlocal offset
        encoded = _xor(key, iv, block, offset)
        digest.update(encoded)
        stream.write(encoded)
        offset += len(block)

    def compress(data):
        buffer.extend(data)
        while len(buffer) >= BLOCK:
            write_block(buffer[:BLOCK])
            del buffer[:BLOCK]

    plain = []
    size = 0
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    for fragment in encoder.iterencode(doc):
        for start in range(0, len(fragment), BLOCK):
            piece = fragment[start:start + BLOCK]
            plain.append(piece)
            size += len(piece)
            if size >= BLOCK:
                compress(compressor.compress("".join(plain).encode("utf-8")))
                plain.clear()
                size = 0
    compress(compressor.compress("".join(plain).encode("utf-8")))
    compress(compressor.flush())
    if buffer:
        write_block(buffer)
    stream.seek(tag_offset)
    stream.write(digest.digest())


def snapshot_chunks(stream, username, key):
    owner_line = stream.readline(65536)
    if not owner_line.endswith(b"\n"):
        raise ValueError("Повреждён заголовок рабочей области.")
    owner = owner_line.decode("utf-8").strip()
    if not username or not key:
        raise PermissionError("Чтобы открыть рабочую область, войдите в аккаунт.")
    if owner.casefold() != username.casefold():
        raise PermissionError(f"Файл принадлежит пользователю «{owner}».")
    iv = stream.read(16)
    tag = stream.read(32)
    if len(iv) != 16 or len(tag) != 32:
        raise ValueError("Повреждён заголовок рабочей области.")
    digest = hmac.new(key, MAGIC + b"\n" + owner_line + iv, hashlib.sha256)
    start = stream.tell()
    while chunk := stream.read(BLOCK):
        digest.update(chunk)
    if not hmac.compare_digest(tag, digest.digest()):
        raise PermissionError("Неверный пароль или файл повреждён.")
    stream.seek(start)
    decompressor = zlib.decompressobj()
    offset = 0
    while chunk := stream.read(BLOCK):
        data = _xor(key, iv, chunk, offset)
        offset += len(chunk)
        while data:
            plain = decompressor.decompress(data, BLOCK)
            if plain:
                yield plain
            data = decompressor.unconsumed_tail
    if not decompressor.eof or decompressor.unused_data:
        raise ValueError("Повреждён сжатый снимок рабочей области.")


class _ChunkReader:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.buffer = bytearray()
        self.position = 0

    def read(self, size):
        if size == 0:
            return b""
        if len(self.buffer) - self.position < size:
            self.buffer = self.buffer[self.position:]
            self.position = 0
            while len(self.buffer) < size:
                chunk = next(self.chunks, None)
                if chunk is None:
                    break
                self.buffer.extend(chunk)
        start = self.position
        self.position += min(size, len(self.buffer) - start)
        return bytes(self.buffer[start:self.position])


def parse_snapshot(chunks, *, fast=False):
    try:
        import ijson
    except ImportError as exc:
        raise RuntimeError("Для чтения рабочей области запустите AURA через «запуск.bat» или установите ijson.") from exc

    reader = _ChunkReader(chunks)
    try:
        if fast:
            records = ijson.items(reader, "", use_float=True)
            result = next(records, None)
            for _ in records:
                pass
            return result

        from ijson.common import ObjectBuilder

        builder = ObjectBuilder()
        for event, value in ijson.basic_parse(reader):
            builder.event(event, float(value) if isinstance(value, Decimal) else value)
        return builder.value
    except (ijson.JSONError, OverflowError) as exc:
        if fast and (isinstance(exc, OverflowError) or "overflow" in str(exc).lower()):
            raise SnapshotNumberOverflow() from exc
        raise ValueError("Повреждены данные рабочей области.") from exc
    except zlib.error as exc:
        raise ValueError("Повреждены данные рабочей области.") from exc
