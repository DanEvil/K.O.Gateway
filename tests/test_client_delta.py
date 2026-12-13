"""Дельта-обновление Android-клиента: control-файл, куски и HTTP-эндпоинты."""

import hashlib
import io
import os

import httpx
import pytest

from app.core import config
from app.main import app
from app.web import delta as delta_mod
from app.web.routes import api_miniapp


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def _payload(size: int = 2_600_000) -> bytes:
    # Псевдослучайные, но воспроизводимые байты: deflate их всё равно сжимает плохо.
    seed = bytearray(hashlib.sha256(b"seed").digest())
    out = bytearray()
    while len(out) < size:
        seed = bytearray(hashlib.sha256(seed).digest())
        out += seed
    return bytes(out[:size])


def _mutate(data: bytes) -> bytes:
    middle = len(data) // 2
    changed = data[:middle] + b"KOGATEWAY-DELTA-PATCH" * 512 + data[middle + 4096:]
    return changed + b"\nnew files appended\n" * 512


@pytest.fixture(autouse=True)
def public_base(monkeypatch):
    monkeypatch.setattr(config, "get_active_sub_domain", lambda: "sub.example.test")


@pytest.fixture(autouse=True)
def clean_caches():
    api_miniapp._apk_meta_cache.clear()
    delta_mod._cache.clear()
    yield
    api_miniapp._apk_meta_cache.clear()
    delta_mod._cache.clear()


@pytest.fixture
def apk(tmp_path, monkeypatch):
    path = tmp_path / "KOGateway-arm64-v8a.apk"
    path.write_bytes(_payload())
    monkeypatch.setattr(api_miniapp, "CLIENT_APK_PATH", str(path))
    monkeypatch.setattr(api_miniapp, "CLIENT_APP_VERSION", "1.0.0")
    monkeypatch.setattr(api_miniapp, "CLIENT_APP_BUILD", 1999)
    monkeypatch.setattr(api_miniapp, "CLIENT_MIN_SUPPORTED_BUILD", 1500)
    return path


def test_splitter_is_deterministic_and_resyncs_after_a_shift():
    data = _payload(1_500_000)
    first = list(delta_mod.split_stream(io.BytesIO(data)))
    second = list(delta_mod.split_stream(io.BytesIO(data)))
    assert first == second
    assert sum(length for _, length, _ in first) == len(data)
    assert all(delta_mod.CHUNK_MIN <= length <= delta_mod.CHUNK_MAX for _, length, _ in first)

    shifted = data[:400_000] + b"inserted-block" * 200 + data[400_000:]
    old_digests = {digest for _, _, digest in first}
    new_chunks = list(delta_mod.split_stream(io.BytesIO(shifted)))
    matched = sum(1 for _, _, digest in new_chunks if digest in old_digests)
    assert matched / len(new_chunks) > 0.9


def test_control_round_trip_and_client_rebuild(tmp_path):
    old_path = tmp_path / "old.apk"
    new_path = tmp_path / "new.apk"
    old_bytes = _payload()
    new_bytes = _mutate(old_bytes)
    old_path.write_bytes(old_bytes)
    new_path.write_bytes(new_bytes)

    control = delta_mod.build_control(str(new_path))
    header = delta_mod.parse_control(control)
    assert header["size"] == len(new_bytes)
    assert header["sha256"] == hashlib.sha256(new_bytes).hexdigest()

    # Так же, как клиент: индексируем куски установленного APK и берём из них всё, что совпало.
    # В control-файле лежат первые DIGEST_BYTES байт SHA-256, клиент у себя режет так же.
    old_chunks = {}
    for offset, length, digest in delta_mod.split_stream(io.BytesIO(old_bytes)):
        old_chunks.setdefault(digest[: delta_mod.DIGEST_BYTES], (offset, length))
    rebuilt = bytearray()
    downloaded = 0
    for length, digest in header["records"]:
        local = old_chunks.get(digest)
        if local is not None and local[1] == length:
            offset, _ = local
            rebuilt += old_bytes[offset:offset + length]
        else:
            downloaded += length
            position = len(rebuilt)
            rebuilt += new_bytes[position:position + length]

    assert bytes(rebuilt) == new_bytes
    assert 0 < downloaded < len(new_bytes) * 0.5


async def test_version_payload_has_delta_endpoints(apk):
    async with _client() as c:
        data = (await c.get("/api/v1/client/version?platform=android&build=1")).json()
    assert data["delta_url"] == "https://sub.example.test/api/v1/client/delta?abi=arm64-v8a"
    assert data["delta_range_url"] == "https://sub.example.test/api/v1/client/apk?abi=arm64-v8a"


async def test_delta_control_endpoint(apk):
    async with _client() as c:
        resp = await c.get("/api/v1/client/delta")
        cached = await c.get("/api/v1/client/delta", headers={"If-None-Match": resp.headers["ETag"]})
    assert resp.status_code == 200
    assert resp.headers["Content-Type"] == "application/octet-stream"
    header = delta_mod.parse_control(resp.content)
    assert header["size"] == apk.stat().st_size
    assert header["sha256"] == hashlib.sha256(apk.read_bytes()).hexdigest()
    assert cached.status_code == 304
    # Кэш на диске рядом с APK: повторная сборка не нужна.
    assert os.path.isfile(str(apk) + delta_mod.CONTROL_SUFFIX)


async def test_range_endpoint_serves_exact_bytes(apk):
    payload = apk.read_bytes()
    async with _client() as c:
        resp = await c.get("/api/v1/client/apk", params={"start": 1000, "end": 9000})
    assert resp.status_code == 200
    assert resp.content == payload[1000:9000]


@pytest.mark.parametrize(
    "params",
    [
        {"start": -1, "end": 10},
        {"start": 10, "end": 10},
        {"start": 0, "end": 10**12},
        {"start": "x", "end": 10},
        {"start": 0, "end": 8 * 1024 * 1024 + 1},
    ],
)
async def test_range_endpoint_rejects_bad_ranges(apk, params):
    async with _client() as c:
        resp = await c.get("/api/v1/client/apk", params=params)
    assert resp.status_code in (400, 416)


async def test_delta_without_apk_is_404(tmp_path, monkeypatch):
    monkeypatch.setattr(api_miniapp, "CLIENT_APK_PATH", str(tmp_path / "missing.apk"))
    async with _client() as c:
        control = await c.get("/api/v1/client/delta")
        area = await c.get("/api/v1/client/apk", params={"start": 0, "end": 10})
    assert control.status_code == 404
    assert area.status_code == 404
