"""Shared helpers for the GitHub issues connector."""

from __future__ import annotations

import math
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional


class ConnectorError(Exception):
    """Base class for expected connector failures."""


class UsageError(ConnectorError):
    """A command-line usage or configuration error."""


@dataclass
class RunStats:
    """Observable counters for one run."""

    requests: int = 0
    waited_seconds: float = 0.0

    def record_wait(self, seconds: float) -> None:
        self.waited_seconds = round(self.waited_seconds + seconds, 6)


def parse_datetime(value: str, *, field: str = "timestamp") -> datetime:
    """Parse an ISO 8601 value and return a naive UTC datetime."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty ISO 8601 timestamp")
    text = value.strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"invalid {field}: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.replace(tzinfo=None)


def format_timestamp(value: Optional[datetime]) -> Optional[str]:
    """Format a naive UTC datetime in the CLI/API whole-second format."""

    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def wire_since(lower_bound: datetime) -> str:
    """Return a conservative, whole-second ``since`` query value.

    GitHub documents ``since`` as "last updated after" without defining
    equality.  Moving one second behind the logical lower bound ensures an
    item exactly at that bound survives either interpretation.  The caller
    still applies the logical bound locally.
    """

    whole_second = lower_bound.replace(microsecond=0)
    return format_timestamp(whole_second.replace(microsecond=0))  # type: ignore[return-value]


def conservative_since(lower_bound: datetime) -> str:
    from datetime import timedelta

    return format_timestamp(lower_bound.replace(microsecond=0) - timedelta(seconds=1))  # type: ignore[return-value]


def sleep_scale() -> float:
    raw = os.environ.get("CONNECTOR_SLEEP_SCALE", "1.0")
    try:
        scale = float(raw)
    except ValueError as exc:
        raise ConnectorError("CONNECTOR_SLEEP_SCALE must be a float") from exc
    if not math.isfinite(scale) or scale < 0:
        raise ConnectorError("CONNECTOR_SLEEP_SCALE must be finite and non-negative")
    return scale


def sleep_scaled(seconds: float) -> None:
    """The connector's single sleep entry point.

    ``seconds`` is the unscaled duration.  Tests use CONNECTOR_SLEEP_SCALE=0
    to eliminate real waiting while keeping the observable unscaled total.
    """

    if seconds < 0 or not math.isfinite(seconds):
        raise ConnectorError("wait duration must be finite and non-negative")
    time.sleep(seconds * sleep_scale())


_REPO_PART = re.compile(r"^[^/\\\s?#]+")


def validate_repo(repo: str) -> str:
    if not isinstance(repo, str):
        raise UsageError("--repo must be OWNER/REPO")
    value = repo.strip()
    parts = value.split("/")
    if len(parts) != 2 or not all(parts):
        raise UsageError("--repo must be OWNER/REPO")
    if any(not _REPO_PART.fullmatch(part) for part in parts):
        raise UsageError("--repo must be OWNER/REPO")
    return value