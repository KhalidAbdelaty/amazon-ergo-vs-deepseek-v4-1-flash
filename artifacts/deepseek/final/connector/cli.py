"""Command line entry point."""

import argparse
import json
import sys
import traceback

from . import sync
from .config import (
    DEFAULT_BASE_URL,
    DEFAULT_MAX_REQUESTS,
    DEFAULT_MAX_WAIT,
    build_config,
)
from .errors import ConfigError


def emit_summary(summary):
    sys.stdout.write(json.dumps(summary, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _error_summary():
    return {
        "status": "error",
        "requests": 0,
        "checkpoint": None,
        "waited_seconds": 0.0,
    }


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write(f"{self.prog}: error: {message}\n")
        emit_summary(_error_summary())
        raise SystemExit(2)


def build_parser():
    parser = _ArgumentParser(
        prog="python -m connector",
        description="Sync GitHub repository issues into DuckDB.",
    )
    subparsers = parser.add_subparsers(
        dest="command", required=True, parser_class=_ArgumentParser
    )
    sync_parser = subparsers.add_parser("sync", help="run one sync")
    sync_parser.add_argument("--repo", required=True, help="OWNER/REPO")
    sync_parser.add_argument("--db", required=True, help="path to a DuckDB database")
    sync_parser.add_argument(
        "--since",
        default=None,
        help="ISO-8601 lower bound (YYYY-MM-DDTHH:MM:SSZ) when no checkpoint exists",
    )
    sync_parser.add_argument(
        "--base-url", default=DEFAULT_BASE_URL, dest="base_url", help="API base URL"
    )
    sync_parser.add_argument(
        "--max-requests",
        type=int,
        default=DEFAULT_MAX_REQUESTS,
        dest="max_requests",
        help="cap on HTTP requests in this run, retries included",
    )
    sync_parser.add_argument(
        "--max-wait",
        type=float,
        default=DEFAULT_MAX_WAIT,
        dest="max_wait",
        help="cap on any single wait in seconds",
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = build_config(args)
    except ConfigError as exc:
        sys.stderr.write(f"error: {exc}\n")
        emit_summary(_error_summary())
        return 2
    try:
        exit_code, summary = sync.execute(config)
    except Exception:
        traceback.print_exc(file=sys.stderr)
        emit_summary(_error_summary())
        return 1
    emit_summary(summary)
    return exit_code
