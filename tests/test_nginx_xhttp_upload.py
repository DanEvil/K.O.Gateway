"""XHTTP uplink POST bodies must fit through the nginx front.

Clients send packet-up / body uplink chunks up to ``scMaxEachPostBytes``
(3 MB for the CDN XHTTP profile, 4 MB for /xhttp). nginx defaults to a 1 MB
body cap, which turns larger POSTs into 413 and throttles upload to a crawl
while GET downloads stay fast. Every XHTTP location must allow the full
chunk size.
"""

import re
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"

# Client/server chunk ceilings the nginx front must accept.
CDN_CHUNK_BYTES = 3_000_000
XHTTP_CHUNK_BYTES = 4_194_304


def _size_bytes(value: str) -> int:
    value = value.strip().lower()
    if value == "0":
        return 0
    match = re.fullmatch(r"(\d+)\s*([kmg]?)", value)
    assert match, f"unsupported nginx size: {value!r}"
    number = int(match.group(1))
    unit = match.group(2)
    return number * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[unit]


def _locations(text: str) -> dict[str, str]:
    """Map location prefix -> block body (one level deep)."""
    text = re.sub(r"#[^\n]*", "", text)
    result: dict[str, str] = {}
    for match in re.finditer(r"location\s+([^\s{]+)\s*\{", text):
        prefix = match.group(1)
        depth = 1
        index = match.end()
        while depth and index < len(text):
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
            index += 1
        result[prefix] = text[match.end():index - 1]
    return result


def _body_limit(block: str, server_text: str) -> int:
    block = re.sub(r"#[^\n]*", "", block)
    server_text = re.sub(r"#[^\n]*", "", server_text)
    limit = re.search(r"client_max_body_size\s+([^;]+);", block)
    if limit:
        return _size_bytes(limit.group(1))
    # nginx default when no directive is set anywhere in the server.
    server_level = re.search(r"client_max_body_size\s+([^;]+);", server_text)
    if server_level:
        return _size_bytes(server_level.group(1))
    return 1024 * 1024


def test_sub_domain_nginx_allows_xhttp_upload_chunks():
    text = (DEPLOY / "nginx-sub-domain.conf").read_text(encoding="utf-8")
    locations = _locations(text)

    cdn_block = locations["/cdn-bjitd7uqe9.json"]
    cdn_limit = _body_limit(cdn_block, text)
    assert cdn_limit == 0 or cdn_limit >= CDN_CHUNK_BYTES

    for prefix in ("/xhttp", "/xhttp-of"):
        limit = _body_limit(locations[prefix], text)
        assert limit == 0 or limit >= XHTTP_CHUNK_BYTES


def test_xhttp_nginx_allows_upload_chunks():
    text = (DEPLOY / "nginx-xhttp.conf").read_text(encoding="utf-8")
    limit = _body_limit(_locations(text)["/xhttp"], text)
    assert limit == 0 or limit >= XHTTP_CHUNK_BYTES


def test_cdn_nginx_forwards_disable_buffering_header_to_cdn_edge():
    """The CDN edge buffers the tail of chunked GET downloads until the
    response ends. Xray already sends ``X-Accel-Buffering: no``, but nginx
    consumes that upstream header and does not forward it, so the edge keeps
    buffering and large downloads stall near 100%. The CDN location must
    re-emit the header on its own response for the edge to disable buffering.
    """
    text = (DEPLOY / "nginx-sub-domain.conf").read_text(encoding="utf-8")
    cdn_block = _locations(text)["/cdn-bjitd7uqe9.json"]
    directives = re.sub(r"\s+", " ", cdn_block)
    assert re.search(
        r'add_header\s+X-Accel-Buffering\s+"?no"?\s+always\s*;',
        directives,
        re.IGNORECASE,
    )
