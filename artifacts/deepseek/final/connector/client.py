"""HTTP access to the GitHub issues endpoint."""

import time
import urllib.parse

import httpx

from . import policy, records
from .errors import (
    MaxWaitError,
    PermanentHTTPError,
    ProtocolError,
    RateLimitExhaustedError,
    RequestCapError,
    TransientExhaustedError,
)

USER_AGENT = "github-issues-analytics-connector/1.0"
API_VERSION = "2026-03-10"
ACCEPT = "application/vnd.github+json"
REQUEST_TIMEOUT = 10.0
MAX_RETRIES = 3
SECONDARY_BASE_WAIT = policy.SECONDARY_BASE_WAIT


def build_headers(token):
    headers = {
        "Accept": ACCEPT,
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _split_link_entries(value):
    entries = []
    buf = []
    in_angle = False
    in_quote = False
    for ch in value:
        if ch == "<" and not in_quote:
            in_angle = True
        elif ch == ">" and not in_quote:
            in_angle = False
        elif ch == '"' and not in_angle:
            in_quote = not in_quote
        if ch == "," and not in_angle and not in_quote:
            entries.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        entries.append("".join(buf))
    return entries


def parse_next_link(header_value):
    """Return the rel=next URL from a Link header, or None if there is none.

    Raises ProtocolError when the header is present but cannot be understood.
    """
    if header_value is None:
        return None
    if not header_value.strip():
        return None
    entries = _split_link_entries(header_value)
    parsed = 0
    next_ref = None
    for entry in entries:
        entry = entry.strip()
        if not entry:
            continue
        if not entry.startswith("<") or ">" not in entry:
            continue
        end = entry.find(">")
        ref = entry[1:end].strip()
        params = entry[end + 1:]
        parsed += 1
        for param in params.split(";"):
            if "=" not in param:
                continue
            key, val = param.split("=", 1)
            if key.strip().lower() != "rel":
                continue
            rels = val.strip().strip('"').split()
            if any(rel.lower() == "next" for rel in rels) and next_ref is None:
                next_ref = ref
    if parsed == 0:
        raise ProtocolError(f"malformed Link header: {header_value!r}")
    if next_ref is None:
        return None
    if not next_ref:
        raise ProtocolError("malformed Link header: empty next URL")
    return next_ref


def _url_key(url):
    parts = urllib.parse.urlsplit(url)
    query = tuple(sorted(urllib.parse.parse_qsl(parts.query, keep_blank_values=True)))
    return (parts.scheme.lower(), parts.netloc.lower(), parts.path, query)


class Fetcher:
    """Sequential, paginating HTTP client with retry and rate-limit handling."""

    def __init__(self, config, waiter):
        self.config = config
        self.waiter = waiter
        self.requests_sent = 0
        self.headers = build_headers(config.token)
        self._client = httpx.Client(
            timeout=httpx.Timeout(REQUEST_TIMEOUT),
            follow_redirects=False,
        )

    def close(self):
        try:
            self._client.close()
        except Exception:
            pass

    def _ensure_cap(self):
        if self.requests_sent >= self.config.max_requests:
            raise RequestCapError(
                f"request cap reached: {self.requests_sent} of "
                f"{self.config.max_requests} requests sent"
            )

    def fetch_issues(self, first_url):
        rows = {}
        max_updated = None
        visited = set()
        url = first_url
        while True:
            visited.add(_url_key(url))
            payload, next_url = self._fetch_page(url)
            for item in payload:
                if not isinstance(item, dict):
                    raise ProtocolError("issue list contained a non-object item")
                if records.is_pull_request(item):
                    continue
                row = records.parse_issue(item)
                if max_updated is None or row.updated_at > max_updated:
                    max_updated = row.updated_at
                existing = rows.get(row.id)
                if existing is None or row.updated_at >= existing.updated_at:
                    rows[row.id] = row
            if next_url is None:
                break
            if _url_key(next_url) in visited:
                raise ProtocolError(f"pagination loop detected at {next_url}")
            url = next_url
        return rows, max_updated

    def _fetch_page(self, url):
        response = self._request_with_retries(url)
        try:
            payload = response.json()
        except Exception as exc:
            raise ProtocolError(f"response body was not valid JSON: {exc}") from exc
        if not isinstance(payload, list):
            raise ProtocolError("response body was not a JSON array")

        next_url = None
        try:
            values = response.headers.get_list("link")
        except AttributeError:
            single = response.headers.get("link")
            values = [single] if single else []
        if values:
            combined = ", ".join(v for v in values if v)
            ref = parse_next_link(combined)
            if ref is not None:
                next_url = urllib.parse.urljoin(str(response.url), ref)
        return payload, next_url

    def _request_with_retries(self, url):
        retries_used = 0
        secondary_hits = 0
        while True:
            self._ensure_cap()
            self.requests_sent += 1
            failure = None
            response = None
            try:
                response = self._client.get(url, headers=self.headers)
            except httpx.TransportError as exc:
                failure = policy.Failure("transient", None, f"transport error: {exc}")
            except httpx.HTTPError as exc:
                raise ProtocolError(f"HTTP client error: {exc}") from exc
            if response is not None:
                status = response.status_code
                if status == 200:
                    return response
                try:
                    text = response.text
                except Exception:
                    text = ""
                failure = policy.classify(status, response.headers, text, time.time())
            if failure.kind == "permanent":
                raise PermanentHTTPError(failure.message)
            if retries_used >= MAX_RETRIES:
                if failure.kind == "rate_limit":
                    raise RateLimitExhaustedError(
                        f"{failure.message} after {retries_used} retries"
                    )
                raise TransientExhaustedError(
                    f"{failure.message} after {retries_used} retries"
                )
            # Do not wait if the retry could not be sent anyway.
            self._ensure_cap()
            wait = failure.wait
            if failure.kind == "transient":
                wait = 1 << retries_used  # 1, 2, 4
            elif wait is None:
                wait = SECONDARY_BASE_WAIT * (2 ** secondary_hits)
                secondary_hits += 1
            if wait > self.config.max_wait:
                raise MaxWaitError(
                    f"required wait of {wait}s exceeds --max-wait "
                    f"of {self.config.max_wait}s"
                )
            retries_used += 1
            self.waiter.sleep(wait)
