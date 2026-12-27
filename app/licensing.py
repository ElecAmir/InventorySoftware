"""Offline licensing for Inventory_Project (v75; v76 ships it as source).

Stdlib-only module. Since v76 it ships to customers as ``licensing.py``
source, so it imports on every Python >= 3.10 (the v75 compiled-only
``licensing.pyc`` forced customers onto CPython 3.12).

Contents:
  * vendored pure-Python Ed25519 (hashlib only), verified against the
    RFC 8032 test vectors 1-3 (see ``python -m licensing --selftest``);
  * hardware fingerprint collection (Windows: winreg + one PowerShell
    Get-CimInstance call; Linux: /etc/machine-id + DMI + lsblk);
  * license codes ``LIC1.<b64url(payload)>.<b64url(sig)>``;
  * 24-hour trial markers in four locations, earliest-wins, with a
    last-seen floor against clock rollback.

Honest limits (see the v75 design document): this is a casual-copy
deterrent and trial mechanism, not copy protection. The caller
(main.py) is shipped as readable source, and a compiled ``.pyc`` is
trivially decompilable. The trial-marker HMAC key is derived from
public material, so it is tamper-*evidence* only.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

LICENSE_VERSION = 1
TRIAL_HOURS = 24
TRIAL_SECONDS = TRIAL_HOURS * 3600

VENDOR_PUBLIC_KEYS = {
    # Vendor keypair "inv-2026-12-a", generated 2026-12-02. The private
    # seed lives ONLY in the vendor's private key file (outside the
    # project tree); it is never in this file, the repo, or a release zip.
    "inv-2026-12-a": "bA0rDzzkHsqX3TXAwq7cTXwTwcNOwpUmhXa6FBXVC58=",
}

VENDOR_PRIMARY_KID = "inv-2026-12-a"

# Marker HMAC key: sha256(b"inventory-license-marker-v1:" + <canonical public
# key bytes>). "Canonical public key bytes" = the raw 32-byte public key of
# the primary vendor key. Derived from public material, so this is
# tamper-evidence against casual editing, not tamper-proofing (see Q4).
_MARKER_KEY_LABEL = b"inventory-license-marker-v1:"


def _primary_public_key_bytes():
    """Raw 32-byte public key of the primary vendor key."""
    b64 = VENDOR_PUBLIC_KEYS.get(VENDOR_PRIMARY_KID)
    if b64:
        try:
            raw = base64.b64decode(b64)
            if len(raw) == 32:
                return raw
        except Exception:
            pass
    # Fallback: first usable key in the table (sorted kid order).
    for kid in sorted(VENDOR_PUBLIC_KEYS):
        try:
            raw = base64.b64decode(VENDOR_PUBLIC_KEYS[kid])
            if len(raw) == 32:
                return raw
        except Exception:
            continue
    return b""


def _marker_key_bytes():
    return hashlib.sha256(_MARKER_KEY_LABEL + _primary_public_key_bytes()).digest()


# Import-time value, per the module surface spec. (The live marker code
# uses _marker_key_bytes() so the value follows the key table.)
MARKER_HMAC_KEY = _marker_key_bytes()

# Test-only hooks (in-process only; NOT env vars). See set_test_public_key /
# set_test_marker_root below.
_TEST_PUBLIC_KEYS = {}
_TEST_MARKER_ROOT = None


def _effective_public_keys():
    keys = dict(VENDOR_PUBLIC_KEYS)
    keys.update(_TEST_PUBLIC_KEYS)
    return keys


def set_test_public_key(pubkey_b64, kid="test"):
    """Install an extra public key in-process only (test harness use).

    The key is usable by verify_license under ``kid`` (default "test").
    It never touches disk and never affects the shipped vendor keys.
    """
    _TEST_PUBLIC_KEYS[kid] = pubkey_b64


def set_test_marker_root(path):
    """Redirect all file trial markers under ``path`` (test harness use)."""
    global _TEST_MARKER_ROOT
    _TEST_MARKER_ROOT = str(path) if path else None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def canonical_json(obj):
    """Canonical JSON bytes: sorted keys, compact separators, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _b64url_encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text):
    if isinstance(text, str):
        text = text.encode("ascii")
    pad = b"=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _parse_iso(value):
    """Parse an ISO-8601 UTC timestamp (naive UTC datetime) or return None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip()
        if not s:
            return None
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = (dt - dt.utcoffset()).replace(tzinfo=None)
    return dt


def _iso_utc(dt):
    """Format a naive-UTC datetime as ISO-8601 with a Z suffix."""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Ed25519 -- vendored pure-Python implementation (hashlib only)
# ---------------------------------------------------------------------------
# Curve: -x^2 + y^2 = 1 + d*x^2*y^2 over GF(2**255 - 19), a = -1.
# Point addition (affine, complete for a = -1):
#   x3 = (x1*y2 + x2*y1) / (1 + d*x1*x2*y1*y2)
#   y3 = (y1*y2 + x1*x2) / (1 - d*x1*x2*y1*y2)
# NOTE the PLUS sign in the y3 numerator. An earlier transcription with a
# minus sign there produces points OFF the curve (2B fails the curve
# equation, B*l != identity). The RFC 8032 vectors below catch this.

_Q = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


def _inv(x):
    return pow(x, _Q - 2, _Q)


def _xrecover(y):
    """Recover the x-coordinate for a given y (x is even)."""
    xx = (y * y - 1) * _inv(_D * y * y + 1) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * _I) % _Q
    if x % 2 != 0:
        x = _Q - x
    return x


_BY = (4 * _inv(5)) % _Q
_B = (_xrecover(_BY), _BY)


def _is_on_curve(point):
    x, y = point
    return (-x * x + y * y - 1 - _D * x * x * y * y) % _Q == 0


def _edwards_add(P, Qp):
    x1, y1 = P
    x2, y2 = Qp
    denom_x = (1 + _D * x1 * x2 * y1 * y2) % _Q
    denom_y = (1 - _D * x1 * x2 * y1 * y2) % _Q
    x3 = (x1 * y2 + x2 * y1) * _inv(denom_x) % _Q
    # Correct formula for a = -1: PLUS in the y numerator (see header note).
    y3 = (y1 * y2 + x1 * x2) * _inv(denom_y) % _Q
    return (x3, y3)


def _scalarmult(P, e):
    """Iterative double-and-add scalar multiplication (no recursion)."""
    Qp = (0, 1)  # identity
    while e > 0:
        if e & 1:
            Qp = _edwards_add(Qp, P)
        P = _edwards_add(P, P)
        e >>= 1
    return Qp


def _encodepoint(point):
    x, y = point
    bits = y | ((x & 1) << 255)
    return bits.to_bytes(32, "little")


def _decodepoint(data):
    if len(data) != 32:
        raise ValueError("bad point length")
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    sign = (data[31] >> 7) & 1
    x = _xrecover(y)
    if (x & 1) != sign:
        x = _Q - x
    point = (x, y)
    if not _is_on_curve(point):
        raise ValueError("point not on curve")
    return point


def _clamp(h):
    h = bytearray(h)
    h[0] &= 248
    h[31] &= 127
    h[31] |= 64
    return int.from_bytes(h, "little")


def ed25519_publickey(seed):
    """Derive the 32-byte Ed25519 public key from a 32-byte seed."""
    if len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = _clamp(h[:32])
    return _encodepoint(_scalarmult(_B, a))


def ed25519_sign(seed, msg):
    """Deterministic Ed25519 signature (64 bytes) over ``msg``."""
    if len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = _clamp(h[:32])
    prefix = h[32:]
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % _L
    R = _scalarmult(_B, r)
    R_enc = _encodepoint(R)
    A_enc = ed25519_publickey(seed)
    k = int.from_bytes(hashlib.sha512(R_enc + A_enc + msg).digest(), "little") % _L
    S = (r + k * a) % _L
    return R_enc + S.to_bytes(32, "little")


def ed25519_verify(pubkey, msg, sig):
    """Verify an Ed25519 signature. Returns True/False, never raises."""
    try:
        if len(pubkey) != 32 or len(sig) != 64:
            return False
        A = _decodepoint(pubkey)
        R = _decodepoint(sig[:32])
        S = int.from_bytes(sig[32:], "little")
        if S >= _L:
            return False
        k = int.from_bytes(hashlib.sha512(sig[:32] + pubkey + msg).digest(),
                           "little") % _L
        return _scalarmult(_B, S) == _edwards_add(R, _scalarmult(A, k))
    except Exception:
        return False


# RFC 8032 section 7.1 test vectors 1-3 (seed, public key, message, signature).
_RFC8032_VECTORS = [
    (
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    (
        "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
        "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
]


def run_selftest():
    """Check the vendored Ed25519 code against RFC 8032 vectors 1-3.

    Returns (passed, failed, messages). Verifies public-key derivation,
    signature generation and signature verification for each vector, plus
    that a tampered message fails verification.
    """
    messages = []
    passed = 0
    failed = 0
    for i, (seed_hex, pk_hex, msg_hex, sig_hex) in enumerate(_RFC8032_VECTORS, 1):
        seed = bytes.fromhex(seed_hex)
        pk = bytes.fromhex(pk_hex)
        msg = bytes.fromhex(msg_hex)
        sig = bytes.fromhex(sig_hex)
        try:
            got_pk = ed25519_publickey(seed)
            if got_pk != pk:
                failed += 1
                messages.append("vector %d: public key mismatch" % i)
                continue
            got_sig = ed25519_sign(seed, msg)
            if got_sig != sig:
                failed += 1
                messages.append("vector %d: signature mismatch" % i)
                continue
            if not ed25519_verify(pk, msg, sig):
                failed += 1
                messages.append("vector %d: verification failed" % i)
                continue
            tampered = bytes([msg[0] ^ 1]) + msg[1:] if msg else b"\x00"
            if ed25519_verify(pk, tampered, sig):
                failed += 1
                messages.append("vector %d: tampered message verified" % i)
                continue
            passed += 1
            messages.append("vector %d: PASS" % i)
        except Exception as exc:  # noqa: BLE001 -- self-test reports, never raises
            failed += 1
            messages.append("vector %d: ERROR %r" % (i, exc))
    return passed, failed, messages


# ---------------------------------------------------------------------------
# Hardware fingerprint
# ---------------------------------------------------------------------------

# Components that count toward the match rule. "mac" is diagnostics only.
_COUNTED_COMPONENTS = ("machineguid", "sysuuid", "board", "disk", "cpu", "machine_id")

_PLACEHOLDERS = {
    "",
    "TO BE FILLED BY O.E.M.",
    "TO BE FILLED BY OEM",
    "TOBEFILEDBYO.E.M.",
    "NONE",
    "NOT APPLICABLE",
    "N/A",
    "DEFAULT STRING",
    "UNKNOWN",
    "FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF",
    "03000200-0400-0500-0006-000700080009",
    "00000000-0000-0000-0000-000000000000",
}


def _is_placeholder(value):
    v = (value or "").strip().upper()
    if v in _PLACEHOLDERS:
        return True
    stripped = v.replace("-", "").replace(" ", "")
    if stripped and len(set(stripped)) == 1 and stripped[0] in ("0", "F"):
        return True
    return False


def _normalise_component(name, value):
    if value is None:
        return ""
    v = str(value).strip().upper()
    if name == "disk":
        v = v.replace(" ", "")
    return v


def _hash_component(name, value):
    """Hash one component value; empty string means 'absent' (no entry)."""
    v = _normalise_component(name, value)
    if not v or _is_placeholder(v):
        return ""
    label = ("inventory-hwid-v1:" + name + ":" + v).encode("utf-8")
    return hashlib.sha256(label).hexdigest()


def _counted(fp):
    return {k: v for k, v in (fp or {}).items() if k in _COUNTED_COMPONENTS}


def hwid_short(fp):
    """First 16 hex chars of sha256(canonical_json(counted fingerprint))."""
    return hashlib.sha256(canonical_json(_counted(fp))).hexdigest()[:16]


def _comparable(stored, current):
    """Components present (non-empty) in BOTH fingerprints.

    Shared by fingerprint_matches and verify_license: the latter needs
    the count to tell "the fingerprint could not be read" apart from
    "wrong machine" (v3.5.2).
    """
    s = _counted(stored)
    c = _counted(current)
    return [k for k in s if s.get(k) and c.get(k)]


def fingerprint_matches(stored, current):
    """Section 3.3 match rule.

    comparable = components present (non-empty) in BOTH fingerprints.
    Pass if >= 3 comparable and >= 3 match, or exactly 2 comparable and
    both match. Otherwise fail. "mac" is never counted.
    """
    s = _counted(stored)
    c = _counted(current)
    comparable = _comparable(stored, current)
    matches = sum(1 for k in comparable if s[k] == c[k])
    if len(comparable) >= 3:
        return matches >= 3
    if len(comparable) == 2:
        return matches == 2
    return False


_FP_CACHE = None


def _collect_windows():
    fp = {}
    # 1. MachineGuid via winreg (read-only, no admin needed).
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography") as key:
            guid, _ = winreg.QueryValueEx(key, "MachineGuid")
        h = _hash_component("machineguid", guid)
        if h:
            fp["machineguid"] = h
    except Exception:
        pass
    # 2-5. One PowerShell Get-CimInstance call (NOT wmic -- removed in
    # Win11 24H2). Returns UUID, board serial, disk serial, CPU ID as JSON.
    try:
        ps = r'''
$sysDrive = $env:SystemDrive
$out = @{ uuid = $null; board = $null; disk = $null; cpu = $null }
try { $out.uuid = (Get-CimInstance Win32_ComputerSystemProduct | Select-Object -First 1).UUID } catch {}
try { $out.board = (Get-CimInstance Win32_BaseBoard | Select-Object -First 1).SerialNumber } catch {}
try { $out.cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).ProcessorId } catch {}
try {
  $disks = Get-CimInstance Win32_DiskDrive
  $serials = @()
  foreach ($d in $disks) { if ($d.SerialNumber) { $serials += $d.SerialNumber.Trim() } }
  $systemSerial = $null
  try {
    $ld = Get-CimInstance Win32_LogicalDisk -Filter ("DeviceID='" + $sysDrive + "'")
    if ($ld) {
      $part = Get-CimInstance -Query ("ASSOCIATORS OF {Win32_LogicalDisk.DeviceID='" + $sysDrive + "'} WHERE AssocClass=Win32_LogicalDiskToPartition")
      if ($part) {
        $disk = Get-CimInstance -Query ("ASSOCIATORS OF {Win32_DiskPartition.DeviceID='" + $part.DeviceID + "'} WHERE AssocClass=Win32_DiskDriveToDiskPartition")
        if ($disk -and $disk.SerialNumber) { $systemSerial = $disk.SerialNumber.Trim() }
      }
    }
  } catch {}
  if ($systemSerial) { $out.disk = $systemSerial }
  elseif ($serials.Count -gt 0) { $out.disk = $serials[0] }
} catch {}
$out | ConvertTo-Json -Compress
'''
        exe = "powershell"
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=20)
        data = json.loads(proc.stdout)
        if isinstance(data, dict):
            for key, name in (("uuid", "sysuuid"), ("board", "board"),
                              ("disk", "disk"), ("cpu", "cpu")):
                h = _hash_component(name, data.get(key))
                if h:
                    fp[name] = h
    except Exception:
        pass
    return fp


def _collect_linux():
    fp = {}
    # /etc/machine-id
    try:
        with open("/etc/machine-id", "r", encoding="utf-8") as f:
            h = _hash_component("machine_id", f.read())
        if h:
            fp["machine_id"] = h
    except Exception:
        pass
    # DMI: system UUID, board serial (product_serial as board fallback).
    for path, name in (("/sys/class/dmi/id/product_uuid", "sysuuid"),
                       ("/sys/class/dmi/id/board_serial", "board")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                h = _hash_component(name, f.read())
            if h:
                fp[name] = h
        except Exception:
            pass
    if "board" not in fp:
        try:
            with open("/sys/class/dmi/id/product_serial", "r", encoding="utf-8") as f:
                h = _hash_component("board", f.read())
            if h:
                fp["board"] = h
        except Exception:
            pass
    # Disk serials via lsblk (first non-empty).
    try:
        proc = subprocess.run(["lsblk", "-dn", "-o", "SERIAL"],
                              capture_output=True, text=True, timeout=10)
        for line in proc.stdout.splitlines():
            h = _hash_component("disk", line)
            if h:
                fp["disk"] = h
                break
    except Exception:
        pass
    return fp


def collect_fingerprint():
    """Collect the hardware fingerprint. Cached per process; never raises.

    Returns a dict of component_name -> sha256 hex. "mac" is included for
    diagnostics only and is never counted by fingerprint_matches /
    hwid_short. Failed components are simply absent.
    """
    global _FP_CACHE
    if _FP_CACHE is not None:
        return dict(_FP_CACHE)
    fp = {}
    try:
        if sys.platform.startswith("win"):
            fp.update(_collect_windows())
        else:
            fp.update(_collect_linux())
    except Exception:
        pass
    # MAC address -- diagnostics only, never a licensing component.
    try:
        node = uuid.getnode()
        mac = ":".join("%02x" % ((node >> (8 * i)) & 0xFF)
                       for i in reversed(range(6)))
        h = _hash_component("mac", mac)
        if h:
            fp["mac"] = h
    except Exception:
        pass
    _FP_CACHE = dict(fp)
    return dict(fp)


def _reset_fingerprint_cache():
    """Test helper: drop the per-process fingerprint cache."""
    global _FP_CACHE
    _FP_CACHE = None


# ---------------------------------------------------------------------------
# License codes
# ---------------------------------------------------------------------------

def build_license_code(payload, private_seed):
    """Build a grouped license code from a payload dict + private seed.

    Code form: LIC1.<base64url(canonical payload)>.<base64url(signature)>,
    displayed grouped in 8-character chunks separated by "-".
    The payload should already carry v, kid, hwid, iat, exp, type, feat,
    name; "v" defaults to LICENSE_VERSION if absent.
    """
    data = dict(payload)
    data.setdefault("v", LICENSE_VERSION)
    payload_bytes = canonical_json(data)
    sig = ed25519_sign(private_seed, payload_bytes)
    body = _b64url_encode(payload_bytes) + "." + _b64url_encode(sig)
    chunks = [body[i:i + 8] for i in range(0, len(body), 8)]
    return "LIC1-" + "-".join(chunks)


def _ungroup_code(code):
    """Parse a license code in either accepted spelling.

    Accepted spellings:
      * raw:    "LIC1.<b64url(payload)>.<b64url(sig)>"
      * grouped: "LIC1-" + the same body split into 8-char chunks joined
        by "-" (as produced by build_license_code).

    NOTE on dashes: base64url itself contains "-" (and "_"), so the
    grouped form CANNOT be parsed by "strip all dashes" -- that would
    also delete dashes that are part of the payload/signature data and
    corrupt the code. Instead the grouped form is ungrouped
    positionally: after the "LIC1-" prefix, a separator sits at every
    9th character (after each 8-char chunk), so exactly those positions
    are dropped and every other "-" is kept as data. Callers (the
    license screen, the activate endpoint) must therefore strip
    whitespace only -- never all dashes -- before calling verify_license.
    Returns the body "b64url(payload).b64url(sig)" or None.
    """
    s = re.sub(r"\s+", "", str(code or ""))
    if not s.startswith("LIC1") or len(s) < 5:
        return None
    if s[4] == ".":
        return s[5:]
    if s[4] != "-":
        return None
    grouped = s[5:]
    chars = []
    for i, ch in enumerate(grouped):
        if i % 9 == 8:
            if ch != "-":
                return None
            continue
        chars.append(ch)
    return "".join(chars)


def verify_license(code, fingerprint, now, check_expiry=True):
    """Verify a license code.

    Returns (ok, payload_or_None, reason) with reason in
    {"ok", "bad_format", "unknown_version", "unknown_key", "bad_signature",
    "expired", "wrong_machine", "issued_in_future",
    "fingerprint_unreadable"}.
    Checks run in order: format, version, key id, signature, issued-at,
    expiry, fingerprint.

    check_expiry=False skips ONLY the expiry check (v82 stacking: the
    DB row's stacked_expires_at, not the code's own exp, governs the
    effective expiry). The issued-at check still applies.
    """
    try:
        body = _ungroup_code(code)
        if body is None:
            return False, None, "bad_format"
        parts = body.split(".")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            return False, None, "bad_format"
        payload_bytes = _b64url_decode(parts[0])
        sig = _b64url_decode(parts[1])
        if len(sig) != 64:
            return False, None, "bad_format"
        payload = json.loads(payload_bytes.decode("utf-8"))
        if not isinstance(payload, dict):
            return False, None, "bad_format"
    except Exception:
        return False, None, "bad_format"

    if payload.get("v") != LICENSE_VERSION:
        return False, None, "unknown_version"
    kid = payload.get("kid")
    keys = _effective_public_keys()
    if kid not in keys:
        return False, None, "unknown_key"
    try:
        pubkey = base64.b64decode(keys[kid])
    except Exception:
        return False, None, "unknown_key"
    if len(pubkey) != 32:
        return False, None, "unknown_key"
    if not ed25519_verify(pubkey, canonical_json(payload), sig):
        return False, None, "bad_signature"

    now_dt = _parse_iso(now) if not isinstance(now, datetime) else now
    if now_dt is None:
        now_dt = datetime.utcnow()
    iat = _parse_iso(payload.get("iat"))
    if iat is not None and iat > now_dt + timedelta(hours=1):
        return False, payload, "issued_in_future"
    exp = payload.get("exp")
    if exp is not None and check_expiry:
        exp_dt = _parse_iso(exp)
        if exp_dt is None:
            return False, None, "bad_format"
        if now_dt >= exp_dt:
            return False, payload, "expired"
    stored_hwid = payload.get("hwid")
    if not isinstance(stored_hwid, dict):
        return False, payload, "wrong_machine"
    # v3.5.2: fewer than 2 comparable components means the CURRENT
    # fingerprint could not be read (e.g. the single PowerShell
    # Get-CimInstance call failed and only MachineGuid came back) --
    # not "wrong machine". The old code returned wrong_machine here,
    # which sent the vendor into a re-issue loop that fails identically
    # while the real cause (fix WMI/PowerShell) was never named.
    if len(_comparable(stored_hwid, fingerprint)) < 2:
        return False, payload, "fingerprint_unreadable"
    if not fingerprint_matches(stored_hwid, fingerprint):
        return False, payload, "wrong_machine"
    return True, payload, "ok"


# ---------------------------------------------------------------------------
# Customer request code (v81) -- one simple code, no PowerShell
# ---------------------------------------------------------------------------
# The customer copies ONE code from the lock screen and sends it to the
# vendor; the vendor tool turns it into a LIC1 activation code. The
# request code is exactly the show_hwid.py output format (fingerprint
# hashes + short hash), base64url-packed under a "REQ1." prefix. Security
# is unchanged: the request code carries exactly the fingerprint hashes
# the LIC1 code itself already carries, and only the vendor's private
# key can sign a license from it.
REQUEST_CODE_PREFIX = "REQ1."


def make_request_code(fingerprint):
    """Build a REQ1 request code from a fingerprint dict."""
    fp = dict(fingerprint or {})
    payload = {"fingerprint": fp, "hwid_short": hwid_short(fp)}
    return REQUEST_CODE_PREFIX + _b64url_encode(canonical_json(payload))


def parse_request_code(code):
    """Parse a REQ1 request code back to a fingerprint dict.

    Raises ValueError on any malformed input: wrong prefix, bad base64,
    bad JSON, wrong shape, missing/empty fingerprint, or a hwid_short
    that does not match the fingerprint it came with.
    """
    s = re.sub(r"\s+", "", str(code or ""))
    if not s.startswith(REQUEST_CODE_PREFIX):
        raise ValueError("not a request code (want a code starting with REQ1.)")
    try:
        raw = _b64url_decode(s[len(REQUEST_CODE_PREFIX):])
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise ValueError("request code is not valid base64/JSON")
    if not isinstance(data, dict):
        raise ValueError("request code must hold a JSON object")
    fp = data.get("fingerprint")
    if not isinstance(fp, dict) or not fp:
        raise ValueError("request code holds no fingerprint")
    unknown = sorted(set(fp) - set(_COUNTED_COMPONENTS) - {"mac"})
    if unknown:
        # v88: only counted components (plus "mac", diagnostics-only)
        # belong in a fingerprint. An unknown key can only come from a
        # hand-built code, and generate_license used to count such junk
        # keys toward the >= 3 rule and issue a license that could never
        # activate (wrong_machine forever).
        raise ValueError("unknown fingerprint component(s): %s"
                         % ", ".join(unknown))
    for k, v in fp.items():
        if not isinstance(k, str) or not k or not isinstance(v, str) or not v:
            raise ValueError("fingerprint component %r is not a non-empty string" % (k,))
    short = data.get("hwid_short")
    if not isinstance(short, str) or not short:
        raise ValueError("request code holds no hwid_short")
    if short != hwid_short(fp):
        raise ValueError("hwid_short does not match the fingerprint")
    return fp


# ---------------------------------------------------------------------------
# Trial markers & effective time
# ---------------------------------------------------------------------------

_REGISTRY_PATH = r"Software\InventoryProject\License"
_REGISTRY_VALUE = "Trial"


def _default_marker_file_paths():
    if sys.platform.startswith("win"):
        program_data = os.environ.get("ProgramData", r"C:\ProgramData")
        app_data = os.environ.get("APPDATA", "")
        paths = [os.path.join(program_data, "InventoryProject", "trial.dat")]
        if app_data:
            paths.append(os.path.join(app_data, "InventoryProject", "trial.dat"))
        return paths
    home = os.path.expanduser("~")
    return [
        os.path.join(home, ".config", "inventory-project", "trial.dat"),
        "/var/lib/inventory-project/trial.dat",
        os.path.join(home, ".local", "share", "inventory-project", "trial.dat"),
    ]


def marker_locations():
    """Platform-specific trial-marker locations.

    Returns a list of (kind, location): kind "registry" (Windows HKCU) or
    "file" (path). The DB row (fourth marker) is handled by the caller
    (main.py), not by this module.
    """
    if _TEST_MARKER_ROOT:
        root = _TEST_MARKER_ROOT
        return [
            ("file", os.path.join(root, "config", "trial.dat")),
            ("file", os.path.join(root, "programdata", "trial.dat")),
            ("file", os.path.join(root, "localshare", "trial.dat")),
        ]
    locations = []
    if sys.platform.startswith("win"):
        locations.append(("registry", "HKCU\\" + _REGISTRY_PATH))
    for path in _default_marker_file_paths():
        locations.append(("file", path))
    return locations


def _read_marker_texts():
    """Yield (kind, location, text) for every readable marker."""
    for kind, loc in marker_locations():
        try:
            if kind == "registry":
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    _REGISTRY_PATH) as key:
                    value, _ = winreg.QueryValueEx(key, _REGISTRY_VALUE)
                yield kind, loc, str(value)
            else:
                with open(loc, "r", encoding="utf-8") as f:
                    yield kind, loc, f.read().strip()
        except Exception:
            continue


def _marker_text(start, last_seen, hwid):
    payload = {"v": 1, "t": _iso_utc(start), "last": _iso_utc(last_seen),
               "hwid": hwid}
    payload_b64 = _b64url_encode(canonical_json(payload))
    tag = hmac.new(_marker_key_bytes(), payload_b64.encode("ascii"),
                   hashlib.sha256).digest()
    return payload_b64 + "." + _b64url_encode(tag)


def _parse_marker(text, expected_hwid):
    """Parse + authenticate one marker text; return dict or None."""
    try:
        text = (text or "").strip()
        payload_b64, tag_b64 = text.split(".")
        expected_tag = hmac.new(_marker_key_bytes(),
                                payload_b64.encode("ascii"),
                                hashlib.sha256).digest()
        tag = _b64url_decode(tag_b64)
        if not hmac.compare_digest(tag, expected_tag):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("v") != 1:
            return None
        start = _parse_iso(payload.get("t"))
        last = _parse_iso(payload.get("last"))
        if start is None or last is None:
            return None
        if payload.get("hwid") != expected_hwid:
            return None  # marker transplanted from another machine: ignore
        return {"started_at": start, "last_seen": last,
                "hwid": payload.get("hwid")}
    except Exception:
        return None


def read_trial_markers():
    """All valid trial markers (HMAC + HWID checked); invalid ones ignored."""
    try:
        expected_hwid = hwid_short(collect_fingerprint())
    except Exception:
        expected_hwid = None
    out = []
    for kind, loc, text in _read_marker_texts():
        parsed = _parse_marker(text, expected_hwid)
        if parsed is not None:
            parsed["location"] = loc
            out.append(parsed)
    return out


def write_trial_marker(start, last_seen):
    """Write the trial marker to every location (best-effort, per location).

    Never raises. A failure to write one location must never prevent
    startup; the other markers still work.
    """
    try:
        hwid = hwid_short(collect_fingerprint())
    except Exception:
        hwid = ""
    try:
        text = _marker_text(start, last_seen, hwid)
    except Exception:
        return
    for kind, loc in marker_locations():
        try:
            if kind == "registry":
                import winreg
                with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,
                                        _REGISTRY_PATH, 0,
                                        winreg.KEY_SET_VALUE) as key:
                    winreg.SetValueEx(key, _REGISTRY_VALUE, 0,
                                      winreg.REG_SZ, text)
            else:
                parent = os.path.dirname(loc)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(loc, "w", encoding="utf-8") as f:
                    f.write(text)
        except Exception:
            continue


def get_trial_state(now):
    """Trial state for ``now``: {status, started_at, ends_at, remaining_seconds}.

    status is "active" | "expired" | "none". remaining_seconds is clamped
    to [0, 24h]; a clock reading before the recorded start still yields
    the full 24 h (the trial cannot be "already started in the future").
    """
    now_dt = _parse_iso(now) if not isinstance(now, datetime) else now
    if now_dt is None:
        now_dt = datetime.utcnow()
    markers = read_trial_markers()
    if not markers:
        return {"status": "none", "started_at": None, "ends_at": None,
                "remaining_seconds": 0}
    start = min(m["started_at"] for m in markers)
    ends = start + timedelta(hours=TRIAL_HOURS)
    remaining = (ends - now_dt).total_seconds()
    remaining = max(0.0, min(float(TRIAL_SECONDS), remaining))
    return {"status": "active" if remaining > 0 else "expired",
            "started_at": start, "ends_at": ends,
            "remaining_seconds": int(remaining)}


_LAST_SEEN_WRITE_MONO = None


def update_last_seen(now):
    """Refresh the markers' last-seen field. Throttled to 1 write / 60 s.

    Best-effort; never raises. Does nothing when no trial marker exists
    (trial creation is the caller's job, in lifespan).
    """
    global _LAST_SEEN_WRITE_MONO
    now_mono = time.monotonic()
    if (_LAST_SEEN_WRITE_MONO is not None
            and now_mono - _LAST_SEEN_WRITE_MONO < 60):
        return
    now_dt = _parse_iso(now) if not isinstance(now, datetime) else now
    if now_dt is None:
        now_dt = datetime.utcnow()
    try:
        markers = read_trial_markers()
        if not markers:
            return
        start = min(m["started_at"] for m in markers)
        write_trial_marker(start, now_dt)
        _LAST_SEEN_WRITE_MONO = now_mono
    except Exception:
        return


# Process-start floor for effective_now (within-run monotonic floor).
_PROCESS_START_WALL = datetime.utcnow()
_PROCESS_START_MONO = time.monotonic()


def _extract_time_state(db):
    """Best-effort read of the server_time row from ``db``.

    ``db`` may be None, a dict, a row-like object with attributes, or a
    SQLAlchemy session. Returns a dict with source/synced_at/clock_ok/
    offset_seconds, or None when nothing usable is available.
    """
    if db is None:
        return None
    if isinstance(db, dict):
        return db
    try:
        if all(hasattr(db, attr) for attr in
               ("source", "synced_at", "clock_ok", "offset_seconds")):
            return {"source": db.source, "synced_at": db.synced_at,
                    "clock_ok": db.clock_ok,
                    "offset_seconds": db.offset_seconds}
    except Exception:
        pass
    try:
        from sqlalchemy import text as _sa_text
        row = db.execute(_sa_text(
            "SELECT offset_seconds, source, synced_at, clock_ok "
            "FROM server_time WHERE id = 1")).fetchone()
        if row is not None:
            return {"offset_seconds": row[0], "source": row[1],
                    "synced_at": row[2], "clock_ok": row[3]}
    except Exception:
        pass
    return None


def _extract_trial_last_seen(db):
    """Best-effort read of license_state.trial_last_seen from ``db``.

    ``db`` may be None, a dict, a row-like object with attributes, or a
    SQLAlchemy session. Returns a naive-UTC datetime or None.

    v88 (D-M3): main.py updates this column on every /api/ request, but
    nothing ever read it as a rollback floor -- if all file/registry
    trial markers were deleted, the trial was judged with a full 24 h
    remaining at wall-10d. effective_now() max()es with it below.
    """
    if db is None:
        return None
    value = None
    if isinstance(db, dict):
        value = db.get("trial_last_seen")
    else:
        try:
            if hasattr(db, "trial_last_seen"):
                value = db.trial_last_seen
        except Exception:
            pass
        if value is None:
            try:
                from sqlalchemy import text as _sa_text
                row = db.execute(_sa_text(
                    "SELECT trial_last_seen FROM license_state "
                    "WHERE id = 1")).fetchone()
                if row is not None:
                    value = row[0]
            except Exception:
                pass
    return _parse_iso(value)


def effective_now(db=None):
    """Effective licensing time (Q5 rule).

    If server_time has a FRESH successful internet sync (source in
    {"ntp.time.ir", "timeapi.io"}, clock_ok, synced within the last
    3 hours), the synced time (wall clock + persisted offset) is used --
    but never below the rollback floors. Otherwise return max(wall
    clock, last_seen high-water mark from the trial markers, the
    license_state.trial_last_seen column, process-start wall +
    monotonic elapsed). Setting the clock back therefore cannot add
    trial hours.

    v88 (D-M2): the NTP branch used to return wall + offset directly,
    bypassing every floor. A sync performed while the wall clock was
    forward stores a negative offset, so after the clock was set back
    the trial (and licence expiry) was judged 30 days in the past
    until the next re-sync -- the trial resurrected.
    v88 (D-M3): the DB row's trial_last_seen is now a floor too.
    """
    wall = datetime.utcnow()
    floor = wall
    try:
        mono_floor = _PROCESS_START_WALL + timedelta(
            seconds=time.monotonic() - _PROCESS_START_MONO)
        floor = max(floor, mono_floor)
    except Exception:
        pass
    try:
        markers = read_trial_markers()
        if markers:
            floor = max(floor, max(m["last_seen"] for m in markers))
    except Exception:
        pass
    try:
        db_last_seen = _extract_trial_last_seen(db)
        if db_last_seen is not None:
            floor = max(floor, db_last_seen)
    except Exception:
        pass
    state = _extract_time_state(db)
    if state:
        try:
            source = str(state.get("source") or "")
            synced = _parse_iso(state.get("synced_at"))
            ok = bool(state.get("clock_ok", True))
            offset = float(state.get("offset_seconds") or 0.0)
            if (source in ("ntp.time.ir", "timeapi.io") and ok
                    and synced is not None):
                age = (wall - synced).total_seconds()
                if 0 <= age <= 3 * 3600:
                    return max(wall + timedelta(seconds=offset), floor)
        except Exception:
            pass
    return floor


# ---------------------------------------------------------------------------
# Self-test
# ---------------------------------------------------------------------------

def _main(argv):
    if "--selftest" in argv:
        passed, failed, messages = run_selftest()
        for msg in messages:
            print(msg)
        print("selftest: %d passed, %d failed" % (passed, failed))
        return 0 if failed == 0 else 1
    print("usage: python -m licensing --selftest")
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
