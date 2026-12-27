#!/usr/bin/env python3
"""Generate a vendor Ed25519 keypair for Inventory_Project licensing.

Usage:
    python tools/licensing/keygen.py <output-path> [--kid inv-2026-12-a]

Writes the 32-byte private seed as base64 to <output-path> and prints the
public key (base64) plus the exact VENDOR_PUBLIC_KEYS line to paste into
app/licensing.py.

SECURITY -- read this before running:
  * The private key file is the ONLY thing that can issue licenses.
    If it is lost, no new license can ever be issued.
  * NEVER put the private key inside the project folder, in the repo, in
    a release zip, or in any file that is sent to a customer. This tool
    refuses to write it inside the project tree and warns loudly.
  * Keep an offline backup (e.g. a USB stick stored separately from the PC).
  * On Windows, os.chmod(path, 0o600) does NOT restrict who can read
    the file (it is a no-op for ACLs). This tool therefore also runs
    icacls to remove inherited permissions and grant access to the
    current user only; if that fails it warns loudly (see
    _restrict_key_acl_windows).
"""

import base64
import os
import secrets
import sys

# Make `import licensing` (app/licensing.py) work from tools/licensing/.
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
        # Different drives (e.g. D:\keys\vendor.pem): commonpath
        # raises -- a path on another drive is never inside the project.
        return False


def _restrict_key_acl_windows(path):
    """Restrict the key file ACL to the current user (Windows only).

    v3.5.2: os.chmod(path, 0o600) is a no-op for ACLs on Windows -- the
    file stays readable by other local users. icacls removes inherited
    permissions and grants full control to the current user only.
    Grant first, then remove inheritance, so a failure midway never
    leaves the file with no usable ACL. Best-effort: returns False
    (caller warns) instead of raising.
    """
    if not sys.platform.startswith("win"):
        return False
    try:
        import subprocess
        user = os.environ.get("USERNAME")
        if not user:
            return False
        steps = (["icacls", path, "/grant:r", "%s:(F)" % user],
                 ["icacls", path, "/inheritance:r"])
        for step in steps:
            proc = subprocess.run(step, capture_output=True, timeout=30)
            if proc.returncode != 0:
                return False
        return True
    except Exception:
        return False


def main(argv):
    import argparse
    parser = argparse.ArgumentParser(
        description="Generate a vendor Ed25519 keypair for licensing.")
    parser.add_argument("output", help="path for the private key file")
    parser.add_argument("--kid", default="inv-2026-12-a",
                        help="key id for this keypair (default: inv-2026-12-a)")
    parser.add_argument("--force", action="store_true",
                        help="overwrite the output file if it already "
                             "exists (default: refuse -- overwriting "
                             "destroys the only key for that kid)")
    args = parser.parse_args(argv)

    out_path = os.path.abspath(args.output)
    if _is_inside_project(out_path):
        print("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
        print("!!! REFUSING TO WRITE THE PRIVATE KEY INSIDE THE PROJECT !!!")
        print("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
        print("The private key must NEVER live in the project folder, the")
        print("repo, or any release zip. Choose a path OUTSIDE the project")
        print("tree, e.g. a private folder on your own machine, and keep an")
        print("offline backup (USB stick stored separately).")
        print("Project root: %s" % _project_root())
        print("Requested path: %s" % out_path)
        return 2

    # v3.5.2: re-running keygen to the same path used to silently
    # overwrite the private key -- destroying the ONLY key that can
    # issue licences under that kid. Refuse unless --force is passed.
    if os.path.isfile(out_path) and not args.force:
        print("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
        print("!!! REFUSING TO OVERWRITE THE EXISTING PRIVATE KEY !!!")
        print("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
        print("A private key already exists at:")
        print("  %s" % out_path)
        print("Overwriting it would destroy the only key that can issue")
        print("licenses under its kid. Re-run with --force only if you")
        print("really mean to replace it (and have a backup).")
        return 2
    if args.kid in licensing.VENDOR_PUBLIC_KEYS:
        print("WARNING: kid %r already exists in app/licensing.py "
              "VENDOR_PUBLIC_KEYS." % args.kid)
        print("A new keypair under the same kid replaces what the app")
        print("verifies against -- pick a different --kid (e.g. "
              "inv-2027-...) unless you are rotating this kid on "
              "purpose.")
    seed = secrets.token_bytes(32)
    pubkey = licensing.ed25519_publickey(seed)
    pub_b64 = base64.b64encode(pubkey).decode("ascii")
    priv_b64 = base64.b64encode(seed).decode("ascii")

    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(priv_b64 + "\n")
    try:
        os.chmod(out_path, 0o600)
    except Exception:
        pass
    if sys.platform.startswith("win") and \
            not _restrict_key_acl_windows(out_path):
        print("WARNING: could not restrict the key file ACL with icacls "
              "-- other local users may be able to read it. Restrict it "
              "by hand (file Properties > Security), or move the key to "
              "a folder only you can open.")

    print("Vendor keypair generated.")
    print("")
    print("Private key file: %s" % out_path)
    print("  >>> KEEP THIS FILE SECRET. Never share it, never commit it,")
    print("  >>> never put it in the project folder or a release zip.")
    print("  >>> Make an offline backup (USB stick, stored separately).")
    print("")
    print("Public key (base64):")
    print(pub_b64)
    print("")
    print("Paste this line into app/licensing.py VENDOR_PUBLIC_KEYS:")
    print('    "%s": "%s",' % (args.kid, pub_b64))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
