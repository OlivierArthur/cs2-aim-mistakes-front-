"""CLI entrypoint launching the CS2 Duel Win Probability frontend on localhost."""

from __future__ import annotations

import argparse
import logging

import uvicorn

from cs2_duel_front.app import create_app
from cs2_duel_front.config import AppConfig

_QUIET_POLL_PATHS = ('"GET /api/jobs', '"GET /api/status', '"GET /api/batches HTTP')


class _SuppressPollSpamFilter(logging.Filter):
    """Keep terminal output clean by filtering high-frequency UI status poll lines."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not ("200" in msg and any(token in msg for token in _QUIET_POLL_PATHS))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the CS2 Duel Win Probability localhost dashboard server."
    )
    parser.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default: 8765)")
    parser.add_argument(
        "--skip-hf-check",
        action="store_true",
        help="Skip checking Hugging Face on startup and load newest local vN bundle directly.",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("uvicorn.access").addFilter(_SuppressPollSpamFilter())
    # Third-party model internals (EBM DLL loading, "Unifying data") are noise for dashboard users
    for noisy in ("interpret", "interpret.utils", "lightgbm", "numexpr"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    cfg = AppConfig.from_env()
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    if args.skip_hf_check:
        cfg.check_hf_on_startup = False

    app = create_app(cfg)
    print(f"\n  CS2 Duel Win Prob Dashboard running at: http://{cfg.host}:{cfg.port}\n")
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")


if __name__ == "__main__":
    main()
