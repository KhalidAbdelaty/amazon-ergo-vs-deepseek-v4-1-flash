"""Retry, rate-limit, and failure classification for HTTP responses."""

import math
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import NamedTuple, Optional

TRANSIENT_STATUSES = frozenset({500, 502, 503, 504})
SECONDARY_BASE_WAIT = 60


class Failure(NamedTuple):
    kind: str  # "transient", "rate_limit", or "permanent"
    wait: Optional[float]  # explicit wait in seconds, or None for defaults
    message: str


def _header_int(headers, name):
    try:
        raw = headers.get(name)
    except Exception:
        return None
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        value = float(text)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return int(value)


def parse_retry_after(raw, now=None):
    """Parse a retry-after header (delta seconds or HTTP date) into seconds."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    now = time.time() if now is None else now
    try:
        return max(int(text), 0)
    except ValueError:
        pass
    try:
        value = float(text)
    except ValueError:
        value = None
    if value is not None:
        if not math.isfinite(value):
            return None
        return max(value, 0.0)
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    wait = math.ceil(parsed.timestamp() - now)
    return max(wait, 0)


def is_rate_limited(headers, body_text):
    """Decide whether a 403 response is a rate limit rather than a permanent denial."""
    if _header_int(headers, "x-ratelimit-remaining") == 0:
        return True
    raw_retry = headers.get("retry-after")
    if raw_retry is not None and str(raw_retry).strip() != "":
        return True
    if body_text:
        lowered = body_text.lower()
        if "rate limit" in lowered or "rate_limit" in lowered or "ratelimit" in lowered:
            return True
    return False


def rate_limit_wait(headers, now=None):
    """Return the explicit wait implied by headers, or None for the 60s default."""
    now = time.time() if now is None else now
    candidates = []
    retry_after = parse_retry_after(headers.get("retry-after"), now)
    if retry_after is not None:
        candidates.append(retry_after)
    remaining = _header_int(headers, "x-ratelimit-remaining")
    reset = _header_int(headers, "x-ratelimit-reset")
    if remaining == 0 and reset is not None:
        wait = math.ceil(reset - now)
        if wait < 0:
            wait = 0
        candidates.append(wait)
    if candidates:
        return max(candidates)
    return None


def classify(status, headers, body_text, now=None):
    """Classify a non-200 HTTP response."""
    if status in TRANSIENT_STATUSES:
        return Failure("transient", None, f"HTTP {status}")
    if status == 429:
        return Failure(
            "rate_limit", rate_limit_wait(headers, now), "HTTP 429 rate limited"
        )
    if status == 403:
        if is_rate_limited(headers, body_text):
            return Failure(
                "rate_limit", rate_limit_wait(headers, now), "HTTP 403 rate limited"
            )
        return Failure("permanent", None, "HTTP 403 forbidden (not a rate limit)")
    return Failure("permanent", None, f"HTTP {status}")
