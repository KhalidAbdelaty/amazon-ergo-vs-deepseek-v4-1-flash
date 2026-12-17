"""GitHub REST client: request flow, pagination, retries, and rate limits."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx

from .util import ConnectorError, RunStats, conservative_since, sleep_scaled


API_VERSION = "2026-03-10"
ACCEPT = "application/vnd.github+json"
USER_AGENT = "github-issues-analytics-connector/1.0"
TRANSIENT_STATUSES = {500, 502, 503, 504}
RETRY_BACKOFF_SECONDS = (1.0, 2.0, 4.0)
MAX_RETRIES = 3


class RequestCapExceeded(ConnectorError):
    pass


class WaitCapExceeded(ConnectorError):
    pass


class PermanentRequestError(ConnectorError):
    pass


class RetriesExhausted(ConnectorError):
    pass


@dataclass
class RateLimitWait:
    seconds: float
    secondary: bool
    description: str


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except (ValueError, AttributeError):
        return None
    if seconds < 0:
        return None
    return seconds


def _parse_reset(value: Optional[str], now: float) -> Optional[float]:
    if value is None:
        return None
    try:
        reset = float(value.strip())
    except (ValueError, AttributeError):
        return None
    # Guard against a nonsensical sub-second "epoch" being treated as now.
    if reset < 0:
        return None
    return max(0.0, reset - now)


def _is_rate_limited(response: httpx.Response) -> bool:
    if response.status_code == 429:
        return True
    if response.status_code != 403:
        return False
    headers = response.headers
    if headers.get("retry-after") is not None:
        return True
    if headers.get("x-ratelimit-remaining", "").strip() == "0":
        return True
    try:
        body = response.json()
    except Exception:
        body = None
    message = ""
    if isinstance(body, dict) and isinstance(body.get("message"), str):
        message = body["message"]
    return "rate limit" in message.lower()


def _rate_limit_wait(
    response: httpx.Response, *, secondary_retry_index: int, now: float
) -> RateLimitWait:
    headers = response.headers
    remaining = headers.get("x-ratelimit-remaining")
    primary_signaled = remaining is not None and remaining.strip() == "0"
    retry_after = _parse_retry_after(headers.get("retry-after"))
    reset_wait = _parse_reset(headers.get("x-ratelimit-reset"), now)

    body_message = ""
    try:
        body = response.json()
    except Exception:
        body = None
    if isinstance(body, dict) and isinstance(body.get("message"), str):
        body_message = body["message"]
    secondary_signaled = (
        retry_after is not None or "secondary" in body_message.lower()
    )

    # A primary response says not to retry before x-ratelimit-reset.
    primary_wait: Optional[float] = None
    if primary_signaled:
        if reset_wait is not None:
            primary_wait = reset_wait
        elif retry_after is not None:
            primary_wait = retry_after
        else:
            primary_wait = 60.0

    # Secondary guidance: retry-after, then reset if remaining is zero,
    # otherwise at least one minute.
    secondary_wait: Optional[float] = None
    if secondary_signaled or not primary_signaled:
        if retry_after is not None:
            secondary_wait = max(1.0, retry_after)
        elif primary_signaled and reset_wait is not None:
            secondary_wait = reset_wait
        elif reset_wait is not None and remaining is not None:
            secondary_wait = reset_wait
        else:
            secondary_wait = 60.0
        secondary_wait *= 2 ** secondary_retry_index

    candidates = []
    if primary_wait is not None:
        candidates.append((primary_wait, False, "primary rate limit"))
    if secondary_wait is not None:
        candidates.append((secondary_wait, True, "secondary rate limit"))
    if not candidates:
        candidates.append((60.0, False, "rate limit"))
    seconds, secondary, description = max(candidates, key=lambda item: item[0])
    return RateLimitWait(seconds=seconds, secondary=secondary, description=description)


class GitHubClient:
    def __init__(
        self,
        *,
        base_url: str,
        token: Optional[str],
        stats: RunStats,
        max_requests: int,
        max_wait: float,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.stats = stats
        self.max_requests = max_requests
        self.max_wait = max_wait
        headers = {
            "Accept": ACCEPT,
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": USER_AGENT,
        }
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(
            headers=headers,
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=False,
            trust_env=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GitHubClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _before_attempt(self) -> None:
        if self.stats.requests >= self.max_requests:
            raise RequestCapExceeded(
                f"request cap ({self.max_requests}) reached before next HTTP request"
            )
        self.stats.requests += 1

    def _wait(self, seconds: float, reason: str) -> None:
        if seconds > self.max_wait:
            raise WaitCapExceeded(
                f"{reason} requires {seconds:g}s, exceeding --max-wait {self.max_wait:g}s"
            )
        self.stats.record_wait(seconds)
        sleep_scaled(seconds)

    def get_with_retries(self, url: str) -> httpx.Response:
        transient_retries = 0
        rate_limit_retries = 0
        secondary_retry_index = 0

        while True:
            self._before_attempt()
            try:
                response = self._client.get(url)
            except (
                httpx.ConnectError,
                httpx.ConnectTimeout,
                httpx.ReadTimeout,
                httpx.WriteTimeout,
                httpx.PoolTimeout,
                httpx.ReadError,
                httpx.WriteError,
                httpx.RemoteProtocolError,
                httpx.NetworkError,
            ) as exc:
                if transient_retries >= MAX_RETRIES:
                    raise RetriesExhausted(
                        f"request failed after {MAX_RETRIES} retries: {exc}"
                    ) from exc
                delay = RETRY_BACKOFF_SECONDS[transient_retries]
                transient_retries += 1
                self._wait(delay, "connection retry")
                continue

            if response.status_code == 200:
                return response

            if response.status_code in TRANSIENT_STATUSES:
                if transient_retries >= MAX_RETRIES:
                    raise RetriesExhausted(
                        f"HTTP {response.status_code} after {MAX_RETRIES} retries"
                    )
                delay = RETRY_BACKOFF_SECONDS[transient_retries]
                transient_retries += 1
                self._wait(delay, f"HTTP {response.status_code} retry")
                continue

            if _is_rate_limited(response):
                if rate_limit_retries >= MAX_RETRIES:
                    raise RetriesExhausted(
                        f"rate limit persisted after {MAX_RETRIES} retries"
                    )
                wait = _rate_limit_wait(
                    response,
                    secondary_retry_index=secondary_retry_index if rate_limit_retries else 0,
                    now=time.time(),
                )
                if wait.secondary:
                    secondary_retry_index += 1
                rate_limit_retries += 1
                self._wait(wait.seconds, wait.description)
                continue

            if response.status_code == 403:
                raise PermanentRequestError("HTTP 403 (not a rate limit)")
            raise PermanentRequestError(f"HTTP {response.status_code}")

    def initial_url(self, owner: str, repo: str, since: Optional[str]) -> str:
        path = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/issues"
        url = self.base_url + path
        query = [
            ("state", "all"),
            ("sort", "created"),
            ("direction", "asc"),
            ("per_page", "100"),
        ]
        if since is not None:
            query.append(("since", since))
        separator = "&"
        return url + "?" + separator.join(f"{key}={quote(value, safe='')} " .rstrip() for key, value in query)


_LINK_PART = re.compile(r"^\s*<([^>]*)>\s*((?:;\s*[^;]*)*)$")
_REL_RE = re.compile(r"\brel\s*=\s*\"([^\"]+)\"", re.IGNORECASE)
_REL_UNQUOTED_RE = re.compile(r"\brel\s*=\s*([^;\s]+)", re.IGNORECASE)


def next_link(link_header: Optional[str], current_url: str) -> Optional[str]:
    """Extract the rel=next URL from a Link header."""

    if not link_header:
        return None
    for part in link_header.split(","):
        match = _LINK_PART.match(part)
        if not match:
            continue
        target, params = match.group(1), match.group(2)
        rel_match = _REL_RE.search(params) or _REL_UNQUOTED_RE.search(params)
        if not rel_match:
            continue
        relations = rel_match.group(1).split()
        if "next" in relations:
            return urljoin(current_url, target)
    return None


def describe_url(url: str) -> str:
    """Keep error messages compact and avoid query noise."""

    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))