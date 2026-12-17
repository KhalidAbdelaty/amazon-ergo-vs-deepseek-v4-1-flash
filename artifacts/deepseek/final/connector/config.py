"""Command line configuration and validation."""

import math
import os
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from .errors import ConfigError

DEFAULT_BASE_URL = "https://api.github.com"
DEFAULT_MAX_REQUESTS = 50
DEFAULT_MAX_WAIT = 300.0

_REPO_RE = re.compile(r"^[^/\s]+/[^/\s]+$")
_SINCE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


@dataclass(frozen=True)
class Config:
    repo: str
    owner: str
    repo_name: str
    db_path: str
    since: datetime | None
    base_url: str
    max_requests: int
    max_wait: float
    token: str | None


def parse_since(value):
    if value is None:
        return None
    if not isinstance(value, str) or not _SINCE_RE.match(value):
        raise ConfigError(
            "--since must be an ISO-8601 UTC timestamp in YYYY-MM-DDTHH:MM:SSZ form"
        )
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ConfigError(f"--since is not a valid timestamp: {value!r}") from exc


def _validate_base_url(value):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("--base-url must not be empty")
    base = value.strip().rstrip("/")
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ConfigError(f"--base-url must be an http(s) URL: {value!r}")
    return base


def build_config(args):
    repo = getattr(args, "repo", None)
    if not isinstance(repo, str) or not _REPO_RE.match(repo):
        raise ConfigError("--repo must be in OWNER/REPO form")
    owner, repo_name = repo.split("/", 1)

    db_path = getattr(args, "db", None)
    if not isinstance(db_path, str) or not db_path.strip():
        raise ConfigError("--db must be a non-empty path")

    max_requests = getattr(args, "max_requests", DEFAULT_MAX_REQUESTS)
    if isinstance(max_requests, bool) or not isinstance(max_requests, int):
        raise ConfigError("--max-requests must be an integer")
    if max_requests < 0:
        raise ConfigError("--max-requests must be >= 0")

    max_wait = getattr(args, "max_wait", DEFAULT_MAX_WAIT)
    if (
        isinstance(max_wait, bool)
        or not isinstance(max_wait, (int, float))
        or not math.isfinite(float(max_wait))
    ):
        raise ConfigError("--max-wait must be a finite number")
    if float(max_wait) < 0:
        raise ConfigError("--max-wait must be >= 0")

    token = os.environ.get("GITHUB_TOKEN")
    if token is not None and token == "":
        token = None

    return Config(
        repo=repo,
        owner=owner,
        repo_name=repo_name,
        db_path=db_path,
        since=parse_since(getattr(args, "since", None)),
        base_url=_validate_base_url(getattr(args, "base_url", DEFAULT_BASE_URL)),
        max_requests=max_requests,
        max_wait=float(max_wait),
        token=token,
    )
