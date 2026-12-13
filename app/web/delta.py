"""Контентно-зависимая дельта APK для автообновления Android-клиента.

Сервер режет опубликованный APK на куски (content-defined chunking) и отдаёт
список: длина + первые 16 байт SHA-256 каждого куска. Клиент режет свой уже
установленный APK теми же правилами, оставляет совпавшие куски у себя и
догружает только дырки. Собранный файл побайтово равен опубликованному, поэтому
подпись остаётся валидной и PackageInstaller принимает обновление.

Формат control-файла:
    b"KOGDLT01"
    uint32  длина заголовка (big endian)
    заголовок: UTF-8 JSON {"v","min","max","mask","digest","size","sha256","chunks"}
    записи: uint32 длина куска + digest первых DIGEST_BYTES байт SHA-256
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import threading
from typing import Iterable, Iterator

MAGIC = b"KOGDLT01"
CHUNK_MIN = 4096
CHUNK_MAX = 65536
CHUNK_MASK = (1 << 14) - 1  # средний кусок ~16 КБ
DIGEST_BYTES = 16
CONTROL_VERSION = 1
CONTROL_SUFFIX = ".kogdelta"

_HEADER_LENGTH = struct.Struct(">I")
_RECORD = struct.Struct(">I%ds" % DIGEST_BYTES)
READ_WINDOW = 1 << 20


def _mix32(value: int) -> int:
    """Murmur3-финализатор: одинаковые константы обязаны быть в Kotlin-клиенте."""
    x = value & 0xFFFFFFFF
    x ^= x >> 16
    x = (x * 0x7FEB352D) & 0xFFFFFFFF
    x ^= x >> 15
    x = (x * 0x846CA68B) & 0xFFFFFFFF
    x ^= x >> 16
    return x


GEAR = tuple(_mix32(i * 0x9E3779B1 + 0x1234567) for i in range(256))


class ChunkSplitter:
    """Потоковый резак: границы зависят только от содержимого, но не от смещения."""

    def __init__(self) -> None:
        self._hash = 0
        self._length = 0
        self._start = 0
        self._digest = hashlib.sha256()

    def feed(self, data: bytes) -> list[tuple[int, int, bytes]]:
        """Возвращает завершённые куски: (смещение, длина, digest)."""
        done: list[tuple[int, int, bytes]] = []
        size = len(data)
        if not size:
            return done
        h = self._hash
        length = self._length
        gear = GEAR
        mask = CHUNK_MASK
        minimum = CHUNK_MIN
        maximum = CHUNK_MAX
        digest = self._digest
        local = 0
        for index, byte in enumerate(data):
            h = ((h << 1) + gear[byte]) & 0xFFFFFFFF
            length += 1
            if length >= minimum and (h & mask == 0 or length >= maximum):
                digest.update(data[local:index + 1])
                done.append((self._start, length, digest.digest()))
                self._start += length
                length = 0
                h = 0
                local = index + 1
                digest = hashlib.sha256()
                self._digest = digest
        if local < size:
            digest.update(data[local:])
        self._hash = h
        self._length = length
        return done

    def finish(self) -> list[tuple[int, int, bytes]]:
        if not self._length:
            return []
        chunk = (self._start, self._length, self._digest.digest())
        self._start += self._length
        self._length = 0
        self._hash = 0
        self._digest = hashlib.sha256()
        return [chunk]

def split_stream(stream) -> Iterator[tuple[int, int, bytes]]:
    splitter = ChunkSplitter()
    while True:
        data = stream.read(READ_WINDOW)
        if not data:
            break
        yield from splitter.feed(data)
    yield from splitter.finish()


def build_control(path: str) -> bytes:
    """Один проход по файлу: общий SHA-256, размер и список кусков."""
    whole = hashlib.sha256()
    records = bytearray()
    count = 0
    splitter = ChunkSplitter()
    with open(path, "rb") as fh:
        while True:
            data = fh.read(READ_WINDOW)
            if not data:
                break
            whole.update(data)
            for _, length, digest in splitter.feed(data):
                records += _RECORD.pack(length, digest[:DIGEST_BYTES])
                count += 1
        for _, length, digest in splitter.finish():
            records += _RECORD.pack(length, digest[:DIGEST_BYTES])
            count += 1
    header = json.dumps(
        {
            "v": CONTROL_VERSION,
            "min": CHUNK_MIN,
            "max": CHUNK_MAX,
            "mask": CHUNK_MASK,
            "digest": DIGEST_BYTES,
            "size": os.path.getsize(path),
            "sha256": whole.hexdigest(),
            "chunks": count,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return b"".join((MAGIC, _HEADER_LENGTH.pack(len(header)), header, bytes(records)))


def parse_control(blob: bytes) -> dict:
    """Разбирает control-файл в заголовок + записи (для тестов и диагностики)."""
    if not blob.startswith(MAGIC):
        raise ValueError("bad magic")
    offset = len(MAGIC)
    if len(blob) < offset + _HEADER_LENGTH.size:
        raise ValueError("short control")
    (header_length,) = _HEADER_LENGTH.unpack_from(blob, offset)
    offset += _HEADER_LENGTH.size
    if header_length <= 0 or offset + header_length > len(blob):
        raise ValueError("bad header length")
    header = json.loads(blob[offset:offset + header_length].decode("utf-8"))
    offset += header_length
    chunks: list[tuple[int, bytes]] = []
    while offset < len(blob):
        if offset + _RECORD.size > len(blob):
            raise ValueError("truncated record")
        length, digest = _RECORD.unpack_from(blob, offset)
        offset += _RECORD.size
        chunks.append((length, digest))
    if header.get("chunks") != len(chunks):
        raise ValueError("chunk count mismatch")
    if sum(length for length, _ in chunks) != header.get("size"):
        raise ValueError("size mismatch")
    header["records"] = chunks
    return header


_cache_lock = threading.Lock()
_cache: dict[str, tuple[str, bytes]] = {}


def control_path(apk_path: str) -> str:
    return apk_path + CONTROL_SUFFIX


def _read_cached_control(path: str, apk_size: int, apk_sha: str) -> bytes | None:
    if not apk_size or not apk_sha:
        return None
    cached = _cache.get(path)
    if cached is not None and cached[0] == apk_sha:
        return cached[1]
    try:
        with open(control_path(path), "rb") as fh:
            blob = fh.read()
        header = parse_control(blob)
    except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if header.get("v") != CONTROL_VERSION:
        return None
    if header.get("size") != apk_size or header.get("sha256") != apk_sha:
        return None
    if header.get("min") != CHUNK_MIN or header.get("max") != CHUNK_MAX:
        return None
    if header.get("mask") != CHUNK_MASK or header.get("digest") != DIGEST_BYTES:
        return None
    _cache[path] = (apk_sha, blob)
    return blob


def ensure_control(apk_path: str, apk_size: int, apk_sha: str) -> bytes:
    """Возвращает control-файл, собирая и кэшируя его на диск при первом запросе."""
    with _cache_lock:
        cached = _read_cached_control(apk_path, apk_size, apk_sha)
        if cached is not None:
            return cached
        if not os.path.isfile(apk_path) or os.path.getsize(apk_path) != apk_size:
            raise FileNotFoundError(apk_path)
        blob = build_control(apk_path)
        header = parse_control(blob)
        if header.get("sha256") != apk_sha:
            raise ValueError("APK changed while building the control file")
        target = control_path(apk_path)
        temp = target + ".tmp"
        with open(temp, "wb") as fh:
            fh.write(blob)
        os.replace(temp, target)
        _cache[apk_path] = (apk_sha, blob)
        return blob


def read_range(path: str, start: int, end: int) -> bytes:
    """Байты [start, end) опубликованного APK."""
    size = os.path.getsize(path)
    if start < 0 or end <= start or end > size:
        raise ValueError("range outside the file")
    with open(path, "rb") as fh:
        fh.seek(start)
        return fh.read(end - start)


def chunk_offsets(records: Iterable[tuple[int, bytes]]) -> Iterator[tuple[int, int, bytes]]:
    offset = 0
    for length, digest in records:
        yield offset, length, digest
        offset += length
