#!/usr/bin/env python3
"""Print this machine's hardware fingerprint + HWID short hash.

Usage:
    python tools/licensing/show_hwid.py [--out file.json]

Prints {"fingerprint": {...}, "hwid_short": "..."} as JSON to stdout.
The customer sends this output to the vendor, who feeds it to
generate_license.py. Only hashes leave the machine -- never raw serials.

Exit code is non-zero if fewer than 3 fingerprint components were
collected (the vendor may still issue the license explicitly with
generate_license.py --force, but a thin fingerprint is fragile: a single
hardware change can then invalidate the license).

PowerShell dependency (Windows): components 2-5 (sysuuid, board, disk,
cpu) come from ONE PowerShell Get-CimInstance call. On a machine
without PowerShell (or with broken WMI) only MachineGuid is collected
-- 1 component -- and this tool exits 2. The customer must fix
PowerShell/WMI and re-run; the vendor cannot work around it.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "app"))

import licensing  # noqa: E402


def main(argv):
    import argparse
    parser = argparse.ArgumentParser(
        description="Show this machine's hardware fingerprint.")
    parser.add_argument("--out", default=None,
                        help="also write the JSON to this file")
    args = parser.parse_args(argv)

    fp = licensing.collect_fingerprint()
    # v3.5.2: count exactly the components the app's match rule counts
    # (licensing._counted). The old "any key except mac" rule would
    # have counted a future collector key the issuer ignores, so the
    # two tools could contradict each other about the same machine.
    counted = licensing._counted(fp)
    out = {"fingerprint": fp, "hwid_short": licensing.hwid_short(fp)}
    text = json.dumps(out, indent=2, sort_keys=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print("written to %s" % args.out, file=sys.stderr)
    print(text)
    if len(counted) < 3:
        print("WARNING: only %d fingerprint component(s) collected "
              "(need >= 3 for a robust license)." % len(counted),
              file=sys.stderr)
        print("Collected components: %s" % sorted(counted),
              file=sys.stderr)
        if sys.platform.startswith("win"):
            print("On Windows, components 2-5 come from one PowerShell "
                  "Get-CimInstance call -- if PowerShell is missing or "
                  "WMI is broken, only MachineGuid is collected. Fix "
                  "PowerShell/WMI and re-run.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
