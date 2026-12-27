#!/usr/bin/env python3
"""Issue a signed license code for a customer's machine.

Usage:
    python tools/licensing/generate_license.py \
        --private-key /path/to/v75-vendor-private-key.pem \
        --hwid '{"fingerprint": {...}, "hwid_short": "..."}' \
        --name "Customer Name / Company" \
        [--perpetual | --days N | --expiry YYYY-MM-DD] [--type perpetual|time-limited] \
        [--kid inv-2026-12-a] [--force] [--out license.txt]

--hwid accepts a REQ1 request code (the one code the customer copies
from the lock screen), a JSON string, or @file (the output of show_hwid.py).
The fingerprint must have >= 3 components; with fewer, the tool warns
and requires --force (a thin fingerprint is fragile: one hardware change
can invalidate the license). With fewer than 2 components the tool
REFUSES outright, even with --force: the app's match rule needs at
least 2 comparable components, so such a license could never activate.

ACCIDENT GUARD: refuses to run if the private-key path is inside the
project tree -- the private key must never live in the project folder.
"""

import base64
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "app"))

import licensing  # noqa: E402


def _project_root():
    return os.path.abspath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", ".."))


def _is_inside_project(path):
    root = _project_root()
    ap = os.path.abspath(path)
    try:
        return os.path.commonpath([ap, root]) == root
    except ValueError:
        return False


def _load_private_seed(path):
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    # Tolerate PEM-style wrappers; the seed is the base64 payload.
    lines = [ln.strip() for ln in text.splitlines()
             if ln.strip() and not ln.strip().startswith("-----")]
    seed = base64.b64decode("".join(lines), validate=True)
    if len(seed) != 32:
        raise ValueError("private key file does not hold a 32-byte seed")
    return seed


def _load_hwid(raw):
    raw = raw.strip()
    if raw.startswith(licensing.REQUEST_CODE_PREFIX):
        return licensing.parse_request_code(raw)
    if raw.startswith("@"):
        with open(raw[1:], "r", encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = json.loads(raw)
    if isinstance(data, dict) and "fingerprint" in data:
        fp = data["fingerprint"]
    else:
        fp = data
    if not isinstance(fp, dict):
        raise ValueError("--hwid must be a fingerprint object or "
                         "show_hwid output")
    # v3.5.2: validate values like parse_request_code does. The REQ1
    # path is safe, but the JSON/@file path used to accept empty
    # strings -- {"board": ""} counted toward the >= 3 rule while only
    # 2 components were ever comparable (same defect class as v88
    # D-minor-1, junk keys; empty values were the uncovered half).
    for k, v in fp.items():
        if not isinstance(k, str) or not k or not isinstance(v, str) or not v:
            raise ValueError("fingerprint component %r is not a "
                             "non-empty string" % (k,))
    return fp


def _iso_utc(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv):
    import argparse
    parser = argparse.ArgumentParser(
        description="Issue a signed license code for a customer machine.")
    parser.add_argument("--private-key", required=True,
                        help="path to the vendor private key file")
    parser.add_argument("--hwid", required=True,
                        help="REQ1 request code, fingerprint JSON string, or @file (show_hwid output)")
    parser.add_argument("--name", default="",
                        help="licensee name / company")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--perpetual", action="store_true", default=False,
                       help="perpetual license (the default when neither "
                            "--days nor --expiry is given)")
    group.add_argument("--days", type=int, default=None,
                       help="license valid for N days from now")
    group.add_argument("--expiry", default=None,
                       help="expiry date YYYY-MM-DD (UTC midnight)")
    parser.add_argument("--type", default=None,
                        help="license type label (default: derived from the "
                             "expiry -- perpetual when no expiry is set, "
                             "time-limited otherwise; an explicit value that "
                             "contradicts the expiry is honoured but warns "
                             "loudly on stderr)")
    parser.add_argument("--kid", default="inv-2026-12-a",
                        help="key id to sign under (default: inv-2026-12-a)")
    parser.add_argument("--force", action="store_true",
                        help="issue with only 2 fingerprint components "
                             "(fewer than 2 is refused: such a license "
                             "could never activate)")
    parser.add_argument("--out", default=None,
                        help="also write the license code to this file")
    args = parser.parse_args(argv)

    key_path = os.path.abspath(args.private_key)
    if _is_inside_project(key_path):
        print("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
        print("!!! REFUSING TO READ A PRIVATE KEY INSIDE THE PROJECT !!!")
        print("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
        print("The private key must NEVER live in the project folder.")
        print("Move it outside the project tree and run again.")
        print("Project root: %s" % _project_root())
        print("Key path: %s" % key_path)
        return 2

    try:
        seed = _load_private_seed(key_path)
    except Exception as exc:
        print("cannot read private key: %r" % (exc,), file=sys.stderr)
        return 2
    # v3.5.2 (auditor B2): the seed must match the public key embedded
    # in the app for this kid. Issuing with a different key file (e.g.
    # a regenerated keypair whose public key was never shipped in the
    # app first) used to print a valid-looking LIC1 code that fails
    # activation with bad_signature and nothing says "wrong key".
    keys = licensing._effective_public_keys()
    # Test hook (v3.5.2): extra public keys for the B2 check, from the
    # environment, so the test suite can run this CLI as a subprocess
    # with a throwaway keypair (the in-process test key registered by
    # conftest does not cross into a subprocess). Format:
    # "kid=b64,kid=b64". This affects ONLY this CLI's key-match check --
    # the app never reads this variable, so an injected key can never
    # make a code activate; and anyone able to set it on the vendor
    # machine already holds the private key file. Never set it in
    # production.
    for _pair in os.environ.get(
            "INVENTORY_GENERATE_LICENSE_TEST_KEYS", "").split(","):
        if "=" in _pair:
            _kid, _b64 = _pair.split("=", 1)
            keys[_kid.strip()] = _b64.strip()
    if args.kid not in keys:
        print("ERROR: unknown kid %r (not in the app's public keys); "
              "a code under this kid could never activate."
              % args.kid, file=sys.stderr)
        return 2
    try:
        expected_pub = base64.b64decode(keys[args.kid])
    except Exception:
        expected_pub = b""
    if licensing.ed25519_publickey(seed) != expected_pub:
        print("ERROR: private key does not match the public key embedded "
              "in the app (kid %s) -- wrong key file?" % args.kid,
              file=sys.stderr)
        print("The code this key would sign can never activate. Use the "
              "key file whose public key is in app/licensing.py, or ship "
              "the new public key in the app first.", file=sys.stderr)
        return 2
    try:
        fp = _load_hwid(args.hwid)
    except Exception as exc:
        print("cannot parse --hwid: %r" % (exc,), file=sys.stderr)
        return 2

    # v88 (D-minor-1): count ONLY the components the app's match rule
    # counts (licensing._COUNTED_COMPONENTS). The old code counted every
    # key except "mac", so a REQ1 with 1 real component + 2 junk keys
    # issued with rc 0 -- and the license could never activate
    # (verify_license -> wrong_machine forever). Unknown keys are now
    # rejected outright in licensing.parse_request_code; a fingerprint
    # passed as JSON/@file is filtered the same way here.
    counted = licensing._counted(fp)
    counted = {k: v for k, v in counted.items()
               if isinstance(v, str) and v}
    if len(counted) < 2:
        # The app's match rule (licensing.fingerprint_matches) needs at
        # least 2 comparable components; a license storing fewer can
        # NEVER activate, so issuing one would only waste the sale.
        # Found by the v75 red-team audit on a 1-component machine.
        print("ERROR: fingerprint has only %d component(s)." % len(counted),
              file=sys.stderr)
        print("A license with fewer than 2 fingerprint components can "
              "NEVER activate: the app requires at least 2 matching "
              "components.", file=sys.stderr)
        print("Refusing to issue, even with --force. Ask the customer to",
              file=sys.stderr)
        print("re-run tools/licensing/show_hwid.py on their machine "
              "(PowerShell must be available) and send the fuller output.",
              file=sys.stderr)
        return 2
    if len(counted) < 3 and not args.force:
        print("ERROR: fingerprint has only %d component(s) "
              "(need >= 3 for a robust license)." % len(counted),
              file=sys.stderr)
        print("Components: %s" % sorted(counted), file=sys.stderr)
        print("Re-run with --force to issue anyway (not recommended).",
              file=sys.stderr)
        return 2
    if len(counted) < 3:
        print("WARNING: issuing with only %d fingerprint component(s) "
              "(--force)." % len(counted), file=sys.stderr)

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    # v88 (D-minor-2): refuse to issue an already-expired code.
    # --days 0 / negative and an --expiry in the past used to return
    # rc 0 and print a dead LIC1 code.
    if args.days is not None and args.days <= 0:
        print("ERROR: --days must be positive (got %d); refusing to "
              "issue an already-expired license." % args.days,
              file=sys.stderr)
        return 2
    exp = None
    if args.days is not None:
        exp = _iso_utc(now + timedelta(days=args.days))
    elif args.expiry is not None:
        try:
            exp_dt = datetime.strptime(args.expiry, "%Y-%m-%d")
        except ValueError:
            print("bad --expiry date (want YYYY-MM-DD)", file=sys.stderr)
            return 2
        if exp_dt <= now:
            print("ERROR: --expiry %s is in the past; refusing to issue "
                  "an already-expired license." % args.expiry,
                  file=sys.stderr)
            return 2
        exp = _iso_utc(exp_dt)

    # v85 (5): the type label is derived from the expiry -- perpetual iff
    # there is no expiry. The old default ("perpetual" regardless of
    # --days/--expiry) issued time-limited codes mislabelled perpetual.
    # An explicit --type is honoured, but one that contradicts the expiry
    # warns loudly: it is almost certainly a mistake.
    if args.type is None:
        args.type = "perpetual" if exp is None else "time-limited"
    elif (args.type == "perpetual" and exp is not None) or \
            (args.type != "perpetual" and exp is None):
        print("ERROR: --type %r contradicts the expiry (exp=%s)."
              % (args.type, exp), file=sys.stderr)
        print("A perpetual label with an expiry (or a time-limited label "
              "without one) is almost certainly a mistake; refusing to "
              "issue. Drop --type and let it be derived from the expiry.",
              file=sys.stderr)
        return 2

    payload = {
        "v": licensing.LICENSE_VERSION,
        "kid": args.kid,
        "hwid": counted,
        "exp": exp,
        "iat": _iso_utc(now),
        "type": args.type,
        "feat": ["core"],
        "name": args.name,
    }
    code = licensing.build_license_code(payload, seed)
    out_failed = False
    if args.out:
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(code + "\n")
            print("written to %s" % args.out, file=sys.stderr)
        except OSError as exc:
            print("ERROR: cannot write --out file %s: %s" % (args.out, exc),
                  file=sys.stderr)
            print("The license code below is still valid -- copy it from "
                  "stdout.", file=sys.stderr)
            out_failed = True
    print(code)
    print("HWID short: %s" % licensing.hwid_short(fp), file=sys.stderr)
    return 2 if out_failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
