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


def _payload(link: str) -> dict:
    body = link[len("wdtt://"):].split("#")[0]
    return json.loads(base64.b64decode(body + "=" * (-len(body) % 4)))


def test_ios_link_carries_video_obfs_and_workers():
    link = "wdtt://94.156.114.115:56000:56001:9000:userpass-x:h1,h2#K.O. Gateway"
    out = sg.wdtt_link_for_platform(link, "ios")
    assert out.startswith("wdtt://")
    payload = _payload(out)
    assert payload["obfs"] == sg.wdtt_obfs_mode() == "video"
    assert payload["workers"] == sg.wdtt_workers() >= 1
    assert payload["ip"] == "94.156.114.115"
    assert payload["dtls"] == "56000"
    assert payload["raw"] == "56001"
    assert payload["pass"] == "userpass-x"
    assert payload["hash"] == "h1,h2"
    assert out.endswith("#K.O. Gateway")


def test_android_link_is_qwdtt_query_with_video_obfs():
    link = "wdtt://94.156.114.115:56000:56001:9000:userpass-x:h1,h2#K.O. Gateway"
    out = sg.wdtt_link_for_platform(link, "android")
    assert out.startswith("qwdtt://config?")
    assert "obfs=video" in out
    assert f"workers={sg.wdtt_workers()}" in out
    assert "mode=raw" in out
    assert "raw_port=56003" in out
    assert "peer=94.156.114.115%3A56000" in out
    assert "hash_source" not in out
    assert "hashes=h1%2Ch2" in out
    assert out.endswith("name=K.O.%20Gateway")


def test_platform_link_without_hashes_is_untouched():
    link = "wdtt://94.156.114.115:56000:56001:9000:userpass-x"
    assert sg._wdtt_link_as_json(link, {"obfs": "video"}) != link
    # Android без хешей оставляет рабочую colon-форму вместо невалидного qWDTT.
    assert sg.wdtt_link_for_platform(link, "android") == link
    assert sg.wdtt_link_for_platform("https://sub.test/s/tok", "ios") == "https://sub.test/s/tok"
    assert sg.wdtt_link_for_platform("", "android") == ""


def test_android_hashes_are_capped_at_six():
    hashes = [f"h{i}" for i in range(9)]
    link = "wdtt://94.156.114.115:56000:56001:9000:userpass-x:" + ",".join(hashes)
    out = sg.wdtt_link_for_platform(link, "android")
    assert "hashes=h0%2Ch1%2Ch2%2Ch3%2Ch4%2Ch5" in out
    assert "h6" not in out


def test_android_workers_are_clamped_to_core_range():
    link = "wdtt://94.156.114.115:56000:56001:9000:userpass-x:h1"
    low = sg._wdtt_qwdtt_link(link, "video", 1)
    high = sg._wdtt_qwdtt_link(link, "video", 999)
    assert "workers=9" in low
    assert "workers=108" in high


