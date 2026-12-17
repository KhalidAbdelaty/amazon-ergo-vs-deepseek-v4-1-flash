"""Orchestration of one sync run."""

import sys
import traceback
from datetime import timedelta
from urllib.parse import quote

from . import store
from .client import Fetcher
from .errors import ConfigError, ConnectorError
from .waits import Waiter


def format_checkpoint(value):
    if value is None:
        return None
    return value.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_since_param(bound):
    """Format the inclusive lower bound as a one-second-overlapping API ``since``."""
    floored = bound.replace(microsecond=0)
    try:
        shifted = floored - timedelta(seconds=1)
    except OverflowError:
        shifted = floored
    return shifted.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_first_url(config, since_param):
    path = "/repos/{}/{}/issues".format(
        quote(config.owner, safe=""), quote(config.repo_name, safe="")
    )
    parts = [
        "state=all",
        "per_page=100",
        "sort=created",
        "direction=asc",
        "page=1",
    ]
    if since_param is not None:
        parts.append("since=" + since_param)
    return config.base_url.rstrip("/") + path + "?" + "&".join(parts)


def _summary(status, requests, checkpoint, waited):
    return {
        "status": status,
        "requests": int(requests),
        "checkpoint": checkpoint,
        "waited_seconds": float(waited),
    }


def execute(config):
    """Run one sync and return ``(exit_code, summary_dict)``.

    Expected failures are reported here; this function does not raise them.
    """
    try:
        waiter = Waiter()
    except ConfigError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1, _summary("error", 0, None, 0.0)

    previous_checkpoint = None
    fetcher = None
    try:
        previous_checkpoint = store.read_checkpoint(config.db_path, config.repo)
        bound = previous_checkpoint if previous_checkpoint is not None else config.since
        since_param = format_since_param(bound) if bound is not None else None
        first_url = build_first_url(config, since_param)
        fetcher = Fetcher(config, waiter)
        rows, max_updated = fetcher.fetch_issues(first_url)
        final_checkpoint = store.write_all(
            config.db_path, config.repo, rows.values(), max_updated
        )
        return 0, _summary(
            "ok",
            fetcher.requests_sent,
            format_checkpoint(final_checkpoint),
            waiter.waited_seconds,
        )
    except ConnectorError as exc:
        sys.stderr.write(f"error: {exc}\n")
    except Exception:
        traceback.print_exc(file=sys.stderr)
    finally:
        if fetcher is not None:
            fetcher.close()

    requests_sent = fetcher.requests_sent if fetcher is not None else 0
    return 1, _summary(
        "error",
        requests_sent,
        format_checkpoint(previous_checkpoint),
        waiter.waited_seconds,
    )
