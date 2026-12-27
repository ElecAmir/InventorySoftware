# -*- coding: utf-8 -*-
"""Single server launcher (v3.8.1): port from app/port.txt, capped log.

Every launch path (scheduled task, control panel,
server.bat) goes through here so the configured port has one source
of truth and logs/server.log can never grow without bound:
10 MB per file, 5 files kept (about 60 MB worst case).
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
APP_DIR = os.path.join(ROOT, "app")
LOG_DIR = os.path.join(ROOT, "logs")
LOG_MAX_BYTES = 10 * 1024 * 1024
LOG_BACKUP_COUNT = 5


def configured_port(root=ROOT):
    """Port from app/port.txt; 8000 when missing/invalid."""
    try:
        with open(os.path.join(root, "app", "port.txt"),
                  encoding="utf-8") as fh:
            port = int(fh.read().strip())
    except (OSError, ValueError):
        return 8000
    return port if 1 <= port <= 65535 else 8000


def log_config(console=False):
    handlers = {
        "file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": os.path.join(LOG_DIR, "server.log"),
            "maxBytes": LOG_MAX_BYTES,
            "backupCount": LOG_BACKUP_COUNT,
            "encoding": "utf-8",
            "formatter": "default",
        },
    }
    names = ["file"]
    if console:
        handlers["console"] = {
            "class": "logging.StreamHandler",
            "formatter": "default",
        }
        names.append("console")
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "format": "%(asctime)s %(levelname)s %(name)s: %(message)s",
            },
        },
        "handlers": handlers,
        "loggers": {
            "uvicorn": {"handlers": names, "level": "INFO",
                        "propagate": False},
            "uvicorn.error": {"handlers": names, "level": "INFO",
                              "propagate": False},
            "uvicorn.access": {"handlers": names, "level": "INFO",
                               "propagate": False},
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inventory_Project server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=0,
                        help="override; default reads app/port.txt")
    parser.add_argument("--console", action="store_true",
                        help="also log to the console window")
    args = parser.parse_args(argv)
    port = args.port if 1 <= args.port <= 65535 else configured_port()
    os.makedirs(LOG_DIR, exist_ok=True)
    os.chdir(APP_DIR)
    if APP_DIR not in sys.path:
        sys.path.insert(0, APP_DIR)
    # v3.8.22: English banner + port-in-use guard. Persian does not
    # render in the Windows server console. The banner also goes to
    # logs/server.log because the control panel discards stdout.
    import startup_banner
    log_path = os.path.join(LOG_DIR, "server.log")
    if not startup_banner.check_port_or_report(args.host, port,
                                               log_path=log_path):
        return 2
    startup_banner.emit(
        startup_banner.banner_lines(startup_banner.app_version(), port),
        log_path=log_path)
    import uvicorn
    try:
        uvicorn.run("main:app", host=args.host, port=port, workers=1,
                    log_config=log_config(console=args.console))
    except OSError as exc:
        # Lost the race between the check above and uvicorn's bind.
        if startup_banner.is_address_in_use(exc):
            startup_banner.emit(startup_banner.port_in_use_lines(port),
                                stream=sys.stderr, log_path=log_path)
            return 2
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
