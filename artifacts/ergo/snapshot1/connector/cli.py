"""Command-line interface for the GitHub issues analytics connector."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from typing import Optional, Sequence

from .sync import run_sync
from .util import ConnectorError, RunStats, UsageError, format_timestamp


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise UsageError(message)


def build_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="python -m connector",
        description="Sync GitHub repository issues into DuckDB.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    sync = subparsers.add_parser(
        "sync", help="fetch issues and atomically update the database"
    )
    sync.add_argument("--repo", required=True, help="repository in OWNER/REPO form")
    sync.add_argument("--db", required=True, help="path to the DuckDB database")
    sync.add_argument("--since", help="initial ISO 8601 lower bound")
    sync.add_argument("--base-url", default="https://api.github.com")
    sync.add_argument("--max-requests", type=int, default=50)
    sync.add_argument("--max-wait", type=float, default=300.0)
    return parser


def _validate_args(args: argparse.Namespace) -> None:
    if not isinstance(args.base_url, str) or not args.base_url.strip():
        raise UsageError("--base-url must be a non-empty URL")
    if not (
        args.base_url.startswith("http://") or args.base_url.startswith("https://")
    ):
        raise UsageError("--base-url must use http or https")
    if args.max_requests < 0:
        raise UsageError("--max-requests must be non-negative")
    if args.max_wait < 0:
        raise UsageError("--max-wait must be non-negative")
    if args.db == "":
        raise UsageError("--db must not be empty")


def _json_summary(status: str, stats: RunStats, error: Optional[str] = None) -> str:
    checkpoint = getattr(stats, "checkpoint", None)
    payload = {
        "status": status,
        "requests": stats.requests,
        "checkpoint": format_timestamp(checkpoint),
        "waited_seconds": stats.waited_seconds,
    }
    if error:
        payload["error"] = error
    return json.dumps(payload, separators=(",", ":"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    stats = RunStats()
    stats.checkpoint = None
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        _validate_args(args)
        args.token = os.environ.get("GITHUB_TOKEN")
        run_sync(args, stats)
        print(_json_summary("ok", stats))
        return 0
    except UsageError as exc:
        print(_json_summary("error", stats, str(exc)))
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ConnectorError as exc:
        print(_json_summary("error", stats, str(exc)))
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(_json_summary("error", stats, f"unexpected error: {exc}"))
        print(f"unexpected error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())