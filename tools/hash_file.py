#!/usr/bin/env python3
"""Print the SHA-256 hex digest of one file.

Used by setup_venv.bat to remember which requirements.txt a venv was built
from. A helper script instead of an inline python -c keeps the batch file
free of parentheses (cmd parses them even inside a for /f command).

Usage: python tools/hash_file.py <path>
Exit 0 and print the digest, or exit 2 on a usage / read error.
"""

import hashlib
import sys


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: hash_file.py <path>", file=sys.stderr)
        return 2
    try:
        with open(argv[0], "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
    except OSError as exc:
        print("cannot read %s: %s" % (argv[0], exc), file=sys.stderr)
        return 2
    print(digest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
