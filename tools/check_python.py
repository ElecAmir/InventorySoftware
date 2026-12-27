#!/usr/bin/env python3
"""Python-interpreter gate for the install chain.

Exit 0 when this interpreter is usable for the project:
  - Python 3.10 or newer, and
  - 64-bit (the shipped wheels are win_amd64 only), and
  - the stdlib ``venv`` module is importable (the installer builds one).

Exit codes: 0 = OK, 1 = too old, 2 = not 64-bit, 3 = no venv module.
The reason is printed to stderr; the .bat callers usually hide it with
``>nul 2>&1`` and only test errorlevel.

The check lives in Python on purpose: a batch ``findstr`` pattern would
hard-code an upper bound -- the v76 pattern ``Python 3.1[0-9]`` accepts
3.10-3.19 but would refuse a future 3.20 or 4.x even though the app
itself has no version-specific code. Comparing ``sys.version_info``
accepts every future release, and the floor (3.10) is the one the
dependencies themselves require (FastAPI, uvicorn, zeroconf, httpx
and starlette all declare ``Requires-Python >= 3.10``).

Usage from server.bat / setup_venv.bat / the .iss::

    python "%~dp0tools\\check_python.py" >nul 2>&1
"""

import importlib.util
import struct
import sys

MINIMUM = (3, 10)
REQUIRED_MODULES = ("venv",)


def check(version):
    """Return 0 if `version` (a sys.version_info-like tuple) is new enough.

    Kept version-only on purpose: the unit tests call it with plain
    tuples, and pointer size is a property of the running interpreter,
    not of a number.
    """
    return 0 if tuple(version[:2]) >= MINIMUM else 1


def check_interpreter(version=None, pointer_bits=None, missing_modules=None):
    """Full gate for the running interpreter; returns an exit code."""
    version = sys.version_info if version is None else version
    if check(version) != 0:
        return 1
    if pointer_bits is None:
        pointer_bits = struct.calcsize("P") * 8
    if pointer_bits != 64:
        return 2
    if missing_modules is None:
        missing_modules = [m for m in REQUIRED_MODULES
                           if importlib.util.find_spec(m) is None]
    if missing_modules:
        return 3
    return 0


def main(argv=None):
    code = check_interpreter()
    if code == 1:
        print("Python 3.10 or newer is required (found %s)."
              % sys.version.split()[0], file=sys.stderr)
    elif code == 2:
        print("A 64-bit Python is required (the wheels are win_amd64 only).",
              file=sys.stderr)
    elif code == 3:
        print("This Python has no venv module; a standard python.org "
              "install is required.", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
