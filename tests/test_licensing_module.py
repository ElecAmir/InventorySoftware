"""Module tests for app/licensing.py (Inventory_Project v75).

Covers, per the v75 design document:
  * RFC 8032 vectors 1-3 through the shipped Ed25519 code;
  * fingerprint match-rule cases;
  * license build/verify round-trip + tampered / wrong-machine /
    expired / issued-in-future rejection;
  * marker HMAC tamper ignored; earliest-wins across markers;
  * clock-rollback floor (last_seen).

These tests use synthetic fingerprints and a throwaway keypair via the
test hook set_test_public_key -- they never touch the real machine's
trial markers (set_test_marker_root points at a tmp dir) or the real
vendor key.
"""

import base64
import json
import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import licensing  # noqa: E402

NOW = datetime(2026, 12, 2, 12, 0, 0)


def test_licensing_module_imports_from_source():
    """v76: the license module ships as .py source (Python >= 3.10).

    Guards the v75 compiled-only setup: the working copy must import
    licensing from its source file, so a release built from it works on
    every Python version instead of only the .pyc's own CPython.
    """
    assert licensing.__file__.endswith(".py"), licensing.__file__
    assert os.path.isfile(licensing.__file__)


def _fp(**overrides):
    """A 5-component synthetic fingerprint (64-hex values)."""
    base = {
        "machineguid": "a" * 64,
        "sysuuid": "b" * 64,
        "board": "c" * 64,
        "disk": "d" * 64,
        "cpu": "e" * 64,
    }
    base.update(overrides)
    return base


def _changed(fp, *names):
    out = dict(fp)
    for name in names:
        out[name] = "f" * 64 if out.get(name) != "f" * 64 else "0" * 64
    return out


@pytest.fixture()
def marker_root(tmp_path):
    prev_root = licensing._TEST_MARKER_ROOT
    licensing.set_test_marker_root(str(tmp_path))
    licensing._LAST_SEEN_WRITE_MONO = None
    yield tmp_path
    licensing.set_test_marker_root(prev_root)


@pytest.fixture()
def test_key():
    """Throwaway keypair installed via the test hook (kid 'test')."""
    seed = bytes(range(32))
    pub = licensing.ed25519_publickey(seed)
    saved_keys = dict(licensing._TEST_PUBLIC_KEYS)
    licensing.set_test_public_key(base64.b64encode(pub).decode("ascii"),
                                  kid="test")
    yield seed
    licensing._TEST_PUBLIC_KEYS.clear()
    licensing._TEST_PUBLIC_KEYS.update(saved_keys)


def _license_payload(fp, exp=None, iat=None, kid="test"):
    return {
        "v": 1,
        "kid": kid,
        "hwid": {k: v for k, v in fp.items() if k != "mac"},
        "exp": exp,
        "iat": (iat or NOW).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "type": "perpetual",
        "feat": ["core"],
        "name": "Test Customer",
    }


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Ed25519 -- RFC 8032 vectors 1-3
# ---------------------------------------------------------------------------

RFC8032 = [
    ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
     "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
     "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
     "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
     "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
     "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
     "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
     "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
     "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
     "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
]


@pytest.mark.parametrize("seed_hex,pk_hex,msg_hex,sig_hex", RFC8032)
def test_rfc8032_vector(seed_hex, pk_hex, msg_hex, sig_hex):
    seed = bytes.fromhex(seed_hex)
    pk = bytes.fromhex(pk_hex)
    msg = bytes.fromhex(msg_hex)
    sig = bytes.fromhex(sig_hex)
    assert licensing.ed25519_publickey(seed) == pk
    assert licensing.ed25519_sign(seed, msg) == sig
    assert licensing.ed25519_verify(pk, msg, sig) is True
    tampered = (bytes([msg[0] ^ 1]) + msg[1:]) if msg else b"\x00"
    assert licensing.ed25519_verify(pk, tampered, sig) is False


def test_selftest_passes():
    passed, failed, _messages = licensing.run_selftest()
    assert (passed, failed) == (3, 0)


# ---------------------------------------------------------------------------
# Fingerprint match rule (design section 3.3)
# ---------------------------------------------------------------------------

def test_match_disk_change_passes():
    assert licensing.fingerprint_matches(_fp(), _changed(_fp(), "disk"))


def test_match_windows_reinstall_passes():
    assert licensing.fingerprint_matches(_fp(), _changed(_fp(), "machineguid"))


def test_match_board_and_disk_passes():
    # Only 2 of 5 components changed -> 3 still match -> pass.
    assert licensing.fingerprint_matches(
        _fp(), _changed(_fp(), "board", "disk"))


def test_match_motherboard_and_disk_fails():
    # Motherboard replacement moves board + sysuuid with it; plus a new
    # disk -> only machineguid + cpu still match (2/5) -> fail, support case.
    assert not licensing.fingerprint_matches(
        _fp(), _changed(_fp(), "board", "sysuuid", "disk"))


def test_match_different_machine_fails():
    other = {k: "9" * 64 for k in _fp()}
    assert not licensing.fingerprint_matches(_fp(), other)


def test_match_two_component_machine():
    two = {"machineguid": "a" * 64, "cpu": "e" * 64}
    assert licensing.fingerprint_matches(two, dict(two))
    assert not licensing.fingerprint_matches(
        two, {"machineguid": "a" * 64, "cpu": "f" * 64})


def test_match_fewer_than_two_comparable_fails():
    one = {"machineguid": "a" * 64}
    assert not licensing.fingerprint_matches(one, dict(one))
    assert not licensing.fingerprint_matches(_fp(), {})


def test_match_mac_never_counted():
    stored = _fp(mac="1" * 64)
    current = _fp(mac="2" * 64)
    assert licensing.fingerprint_matches(stored, current)
    # hwid_short ignores mac too: a NIC change must not move the HWID.
    assert licensing.hwid_short(stored) == licensing.hwid_short(current)


def test_match_three_component_machine_no_slack():
    three = {"machineguid": "a" * 64, "sysuuid": "b" * 64, "disk": "d" * 64}
    assert licensing.fingerprint_matches(three, dict(three))
    changed = dict(three, disk="f" * 64)
    assert not licensing.fingerprint_matches(three, changed)


def test_hwid_short_stable_and_16_hex():
    short = licensing.hwid_short(_fp())
    assert len(short) == 16 and all(c in "0123456789abcdef" for c in short)
    assert licensing.hwid_short(_fp()) == short
    assert licensing.hwid_short(_changed(_fp(), "disk")) != short


# ---------------------------------------------------------------------------
# License build / verify
# ---------------------------------------------------------------------------

def test_license_round_trip(test_key):
    fp = _fp()
    code = licensing.build_license_code(_license_payload(fp), test_key)
    assert code.startswith("LIC1-")
    ok, payload, reason = licensing.verify_license(code, fp, NOW)
    assert (ok, reason) == (True, "ok")
    assert payload["name"] == "Test Customer"
    assert payload["type"] == "perpetual"


def test_license_raw_form_also_verifies(test_key):
    fp = _fp()
    code = licensing.build_license_code(_license_payload(fp), test_key)
    raw = "LIC1." + licensing._ungroup_code(code)
    ok, _payload, reason = licensing.verify_license(raw, fp, NOW)
    assert (ok, reason) == (True, "ok")


def test_license_pasted_with_whitespace_verifies(test_key):
    fp = _fp()
    code = licensing.build_license_code(_license_payload(fp), test_key)
    pasted = "\n  " + " ".join(
        code[i:i + 16] for i in range(0, len(code), 16)) + "\n"
    ok, _payload, reason = licensing.verify_license(pasted, fp, NOW)
    assert (ok, reason) == (True, "ok")


def test_license_tampered_payload_rejected(test_key):
    fp = _fp()
    code = licensing.build_license_code(_license_payload(fp), test_key)
    body = licensing._ungroup_code(code)
    payload_b64, sig_b64 = body.split(".")
    # Flip a character in the middle of the payload segment (a real bit).
    i = len(payload_b64) // 2
    ch = "A" if payload_b64[i] != "A" else "B"
    bad = "LIC1." + payload_b64[:i] + ch + payload_b64[i + 1:] + "." + sig_b64
    ok, _payload, reason = licensing.verify_license(bad, fp, NOW)
    assert ok is False and reason in ("bad_format", "bad_signature")


def test_license_tampered_signature_rejected(test_key):
    fp = _fp()
    code = licensing.build_license_code(_license_payload(fp), test_key)
    body = licensing._ungroup_code(code)
    payload_b64, sig_b64 = body.split(".")
    i = len(sig_b64) // 2
    ch = "A" if sig_b64[i] != "A" else "B"
    bad = "LIC1." + payload_b64 + "." + sig_b64[:i] + ch + sig_b64[i + 1:]
    ok, _payload, reason = licensing.verify_license(bad, fp, NOW)
    assert ok is False and reason == "bad_signature"


def test_license_wrong_machine_rejected(test_key):
    fp = _fp()
    code = licensing.build_license_code(_license_payload(fp), test_key)
    ok, _payload, reason = licensing.verify_license(
        code, _changed(fp, "board", "disk", "cpu"), NOW)
    assert ok is False and reason == "wrong_machine"


def test_license_expired_rejected(test_key):
    fp = _fp()
    payload = _license_payload(fp, exp=_iso(NOW - timedelta(hours=1)))
    code = licensing.build_license_code(payload, test_key)
    ok, _payload, reason = licensing.verify_license(code, fp, NOW)
    assert ok is False and reason == "expired"


def test_license_time_limited_valid(test_key):
    fp = _fp()
    payload = _license_payload(fp, exp=_iso(NOW + timedelta(days=365)))
    code = licensing.build_license_code(payload, test_key)
    ok, _payload, reason = licensing.verify_license(code, fp, NOW)
    assert (ok, reason) == (True, "ok")


def test_license_issued_in_future_rejected(test_key):
    fp = _fp()
    payload = _license_payload(fp, iat=NOW + timedelta(hours=2))
    code = licensing.build_license_code(payload, test_key)
    ok, _payload, reason = licensing.verify_license(code, fp, NOW)
    assert ok is False and reason == "issued_in_future"


def test_license_issued_slightly_in_future_tolerated(test_key):
    fp = _fp()
    payload = _license_payload(fp, iat=NOW + timedelta(minutes=30))
    code = licensing.build_license_code(payload, test_key)
    ok, _payload, reason = licensing.verify_license(code, fp, NOW)
    assert (ok, reason) == (True, "ok")


def test_license_unknown_key_rejected(test_key):
    fp = _fp()
    payload = _license_payload(fp, kid="inv-2099-zz")
    code = licensing.build_license_code(payload, test_key)
    ok, _payload, reason = licensing.verify_license(code, fp, NOW)
    assert ok is False and reason == "unknown_key"


def test_license_unknown_version_rejected(test_key):
    fp = _fp()
    payload = _license_payload(fp)
    payload["v"] = 99
    code = licensing.build_license_code(payload, test_key)
    ok, _payload, reason = licensing.verify_license(code, fp, NOW)
    assert ok is False and reason == "unknown_version"


def test_license_bad_format_rejected(test_key):
    fp = _fp()
    for bad in ("", "hello", "LIC1-", "LIC1.abc", "LIC2." + "a" * 10):
        ok, _payload, reason = licensing.verify_license(bad, fp, NOW)
        assert ok is False and reason == "bad_format", bad


def test_license_vendor_key_verifies(test_key):
    """A license signed with the real vendor keypair verifies against the
    embedded vendor public key (keygen output is the trust anchor)."""
    import base64 as _b64
    key_path = os.environ.get("V75_VENDOR_KEY")
    if not key_path or not os.path.exists(key_path):
        pytest.skip("V75_VENDOR_KEY not set (vendor keypair file)")
    seed = _b64.b64decode(open(key_path).read().strip())
    fp = _fp()
    payload = _license_payload(fp, kid="inv-2026-12-a")
    code = licensing.build_license_code(payload, seed)
    ok, _payload, reason = licensing.verify_license(code, fp, NOW)
    assert (ok, reason) == (True, "ok")


# ---------------------------------------------------------------------------
# Trial markers
# ---------------------------------------------------------------------------

def test_trial_no_markers(marker_root):
    assert licensing.get_trial_state(NOW)["status"] == "none"


def test_trial_starts_and_counts_down(marker_root):
    start = NOW - timedelta(hours=1)
    licensing.write_trial_marker(start, NOW)
    state = licensing.get_trial_state(NOW)
    assert state["status"] == "active"
    assert state["started_at"] == start
    assert state["remaining_seconds"] == pytest.approx(23 * 3600, abs=2)


def test_trial_expired_after_24h(marker_root):
    start = NOW - timedelta(hours=25)
    licensing.write_trial_marker(start, NOW - timedelta(hours=1))
    state = licensing.get_trial_state(NOW)
    assert state["status"] == "expired"
    assert state["remaining_seconds"] == 0


def test_trial_earliest_wins_across_markers(marker_root):
    start_old = NOW - timedelta(hours=10)
    start_new = NOW - timedelta(hours=1)
    # Write the newer marker to every location, then overwrite ONE
    # location with the older start: earliest must win.
    licensing.write_trial_marker(start_new, NOW)
    locations = [loc for kind, loc in licensing.marker_locations()
                 if kind == "file"]
    assert len(locations) >= 2
    hwid = licensing.hwid_short(licensing.collect_fingerprint())
    old_text = licensing._marker_text(start_old, NOW, hwid)
    with open(locations[0], "w", encoding="utf-8") as f:
        f.write(old_text)
    state = licensing.get_trial_state(NOW)
    assert state["started_at"] == start_old
    assert state["remaining_seconds"] == pytest.approx(14 * 3600, abs=2)


def test_trial_tampered_marker_ignored(marker_root):
    start = NOW - timedelta(hours=1)
    licensing.write_trial_marker(start, NOW)
    locations = [loc for kind, loc in licensing.marker_locations()
                 if kind == "file"]
    # Corrupt the HMAC tag of the first marker (edit the date in Notepad
    # would do the same): it must be ignored, the others still count.
    with open(locations[0], "r", encoding="utf-8") as f:
        text = f.read()
    payload_b64, _tag = text.split(".")
    bad_tag = base64.urlsafe_b64encode(b"\x00" * 32).rstrip(b"=").decode()
    with open(locations[0], "w", encoding="utf-8") as f:
        f.write(payload_b64 + "." + bad_tag)
    markers = licensing.read_trial_markers()
    assert len(markers) == len(locations) - 1
    state = licensing.get_trial_state(NOW)
    assert state["status"] == "active"
    assert state["started_at"] == start


def test_trial_all_markers_tampered_means_no_trial(marker_root):
    licensing.write_trial_marker(NOW - timedelta(hours=1), NOW)
    for kind, loc in licensing.marker_locations():
        if kind == "file":
            with open(loc, "w", encoding="utf-8") as f:
                f.write("garbage.not-a-marker")
    assert licensing.read_trial_markers() == []
    assert licensing.get_trial_state(NOW)["status"] == "none"


def test_trial_marker_wrong_hwid_ignored(marker_root):
    start = NOW - timedelta(hours=1)
    licensing.write_trial_marker(start, NOW)
    locations = [loc for kind, loc in licensing.marker_locations()
                 if kind == "file"]
    foreign = licensing._marker_text(start, NOW, "0000000000000000")
    with open(locations[0], "w", encoding="utf-8") as f:
        f.write(foreign)
    markers = licensing.read_trial_markers()
    assert len(markers) == len(locations) - 1
    assert licensing.get_trial_state(NOW)["status"] == "active"


def test_trial_clock_before_start_clamps_to_full_day(marker_root):
    start = NOW + timedelta(hours=5)  # clock was set back before first run
    licensing.write_trial_marker(start, start)
    state = licensing.get_trial_state(NOW)
    assert state["status"] == "active"
    assert state["remaining_seconds"] == 24 * 3600


# ---------------------------------------------------------------------------
# Clock-rollback floor (Q5)
# ---------------------------------------------------------------------------

def test_effective_now_last_seen_floor(marker_root):
    """A marker whose last_seen is in the future (clock was rolled back
    after the app last ran) holds effective_now at that high-water mark."""
    start = datetime.utcnow() - timedelta(hours=1)
    future_last = datetime.utcnow() + timedelta(hours=2)
    licensing.write_trial_marker(start, future_last)
    eff = licensing.effective_now()
    assert eff >= future_last - timedelta(seconds=5)


def test_effective_now_without_markers_is_wall_clock(marker_root):
    before = datetime.utcnow()
    eff = licensing.effective_now()
    after = datetime.utcnow()
    assert before - timedelta(seconds=2) <= eff <= after + timedelta(seconds=2)


def test_effective_now_fresh_ntp_sync_uses_offset(marker_root):
    """Fresh internet sync (source ntp.time.ir, <3h old, clock_ok) wins."""
    wall = datetime.utcnow()
    synced = wall - timedelta(minutes=30)
    db = {"source": "ntp.time.ir", "synced_at": synced,
          "clock_ok": True, "offset_seconds": 3600.0}
    eff = licensing.effective_now(db)
    assert abs((eff - wall).total_seconds() - 3600.0) < 5


def test_effective_now_stale_sync_falls_back_to_wall(marker_root):
    wall = datetime.utcnow()
    synced = wall - timedelta(hours=5)  # older than the 3 h freshness window
    db = {"source": "ntp.time.ir", "synced_at": synced,
          "clock_ok": True, "offset_seconds": 3600.0}
    eff = licensing.effective_now(db)
    assert abs((eff - wall).total_seconds()) < 5


def test_update_last_seen_throttled(marker_root):
    start = NOW - timedelta(hours=1)
    licensing.write_trial_marker(start, NOW)
    licensing._LAST_SEEN_WRITE_MONO = None
    licensing.update_last_seen(NOW + timedelta(minutes=10))
    first = licensing.read_trial_markers()
    assert first and max(m["last_seen"] for m in first) == NOW + timedelta(minutes=10)
    # Second call inside 60 s must not rewrite.
    licensing.update_last_seen(NOW + timedelta(minutes=20))
    second = licensing.read_trial_markers()
    assert max(m["last_seen"] for m in second) == NOW + timedelta(minutes=10)


def test_collect_fingerprint_never_raises(marker_root):
    fp = licensing.collect_fingerprint()
    assert isinstance(fp, dict)
    # Second call returns the cached copy.
    assert licensing.collect_fingerprint() == fp
    assert licensing.hwid_short(fp)


def test_marker_locations_are_outside_app(marker_root):
    for kind, loc in licensing.marker_locations():
        assert kind in ("file", "registry")
        if kind == "file":
            assert "v75-work-A" not in loc and "user-file-3d72cf67" not in loc


# =====================================================================
# Request code (v81): one simple code, no PowerShell
# =====================================================================

def test_request_code_round_trip():
    """make -> parse returns the identical fingerprint."""
    fp = _fp()
    code = licensing.make_request_code(fp)
    assert code.startswith("REQ1.")
    assert licensing.parse_request_code(code) == fp


def test_request_code_keeps_mac():
    """'mac' is diagnostic-only for matching but still round-trips."""
    fp = _fp(mac="aa" * 32)
    assert licensing.parse_request_code(licensing.make_request_code(fp)) == fp


def test_request_code_tolerates_pasted_whitespace():
    fp = _fp()
    code = licensing.make_request_code(fp)
    assert licensing.parse_request_code("  " + code + "\n") == fp


def test_request_code_rejects_bad_prefix():
    with pytest.raises(ValueError):
        licensing.parse_request_code("LIC1.aaaa.bbbb")
    with pytest.raises(ValueError):
        licensing.parse_request_code("REQ2.aaaa")


def test_request_code_rejects_bad_base64():
    with pytest.raises(ValueError):
        licensing.parse_request_code("REQ1.!!!not-base64!!!")


def test_request_code_rejects_bad_json():
    bad = "REQ1." + licensing._b64url_encode(b"not json")
    with pytest.raises(ValueError):
        licensing.parse_request_code(bad)


def test_request_code_rejects_missing_keys():
    no_fp = "REQ1." + licensing._b64url_encode(
        licensing.canonical_json({"hwid_short": "x" * 16}))
    with pytest.raises(ValueError):
        licensing.parse_request_code(no_fp)
    no_short = "REQ1." + licensing._b64url_encode(
        licensing.canonical_json({"fingerprint": _fp()}))
    with pytest.raises(ValueError):
        licensing.parse_request_code(no_short)


def test_request_code_rejects_tampered_short():
    fp = _fp()
    tampered = {"fingerprint": fp, "hwid_short": "0" * 16}
    code = "REQ1." + licensing._b64url_encode(
        licensing.canonical_json(tampered))
    with pytest.raises(ValueError):
        licensing.parse_request_code(code)


def test_request_code_rejects_tampered_fingerprint():
    """Same short hash, different fingerprint: the short no longer matches."""
    fp = _fp()
    other = dict(fp, cpu="f" * 64)
    tampered = {"fingerprint": other, "hwid_short": licensing.hwid_short(fp)}
    code = "REQ1." + licensing._b64url_encode(
        licensing.canonical_json(tampered))
    with pytest.raises(ValueError):
        licensing.parse_request_code(code)


def test_request_code_matches_show_hwid_format():
    """The code is exactly the show_hwid.py output format, packed."""
    fp = _fp()
    code = licensing.make_request_code(fp)
    raw = licensing._b64url_decode(code[len("REQ1."):])
    data = json.loads(raw.decode("utf-8"))
    assert data == {"fingerprint": fp, "hwid_short": licensing.hwid_short(fp)}
