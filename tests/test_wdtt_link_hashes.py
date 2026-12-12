"""wdtt:// ссылки: VK-хэши читаются и подставляются без потери остальных полей."""
import base64
import json

from app.services import sub_generator as sg


def _b64(payload: dict) -> str:
    raw = json.dumps(payload).encode("utf-8")
    return "wdtt://" + base64.b64encode(raw).decode("ascii")


def test_hashes_from_colon_link():
    link = "wdtt://94.156.114.115:56000:56001::userpass-x:vkhash1#VK Turn"
    assert sg._wdtt_link_hashes(link) == ["vkhash1"]


def test_placeholder_is_not_a_hash():
    for link in (
        "wdtt://94.156.114.115:56000:56001:9000:userpass-x:VK_HASH",
        "wdtt://94.156.114.115:56000:56001::userpass-x:VK_HASH#WDTT",
    ):
        assert sg._wdtt_link_hashes(link) == []


def test_colon_link_keeps_password_and_fragment():
    link = "wdtt://94.156.114.115:56000:56001::userpass-x:VK_HASH#VK Turn"
    patched = sg._wdtt_link_with_hashes(link, ["h1", "h2"])
    assert patched == "wdtt://94.156.114.115:56000:56001::userpass-x:h1,h2#VK Turn"
    assert sg._wdtt_link_hashes(patched) == ["h1", "h2"]


def test_colon_link_with_raw_port_keeps_its_shape():
    link = "wdtt://94.156.114.115:56000:56001:9000:userpass-x:VK_HASH"
    patched = sg._wdtt_link_with_hashes(link, "h9")
    assert patched == "wdtt://94.156.114.115:56000:56001:9000:userpass-x:h9"


def test_base64_link_gets_hash_and_keeps_payload():
    link = _b64({"ps": "WDTT", "add": "1.2.3.4", "dtls": 56000, "pass": "pw"})
    patched = sg._wdtt_link_with_hashes(link, ["h1", "h2"])
    assert patched.startswith("wdtt://")
    payload = json.loads(base64.b64decode(patched[len("wdtt://"):]))
    assert payload["hash"] == "h1,h2"
    assert payload["pass"] == "pw"
    assert payload["add"] == "1.2.3.4"
    assert sg._wdtt_link_hashes(patched) == ["h1", "h2"]


def test_base64_link_hash_is_detected():
    link = _b64({"add": "1.2.3.4", "dtls": 56000, "hash": "h1"})
    assert sg._wdtt_link_hashes(link) == ["h1"]


def test_empty_hashes_leave_link_untouched():
    link = "wdtt://94.156.114.115:56000:56001::userpass-x:VK_HASH"
    assert sg._wdtt_link_with_hashes(link, []) == link
    assert sg._wdtt_link_with_hashes("https://example.test/s/tok", ["h1"]) == "https://example.test/s/tok"
