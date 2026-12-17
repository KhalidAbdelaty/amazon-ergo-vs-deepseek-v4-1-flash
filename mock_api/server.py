"""Deterministic local mock of GitHub's "List repository issues" endpoint.

The mock follows the frozen docs bundle: `state` defaults to `open`, `sort`
defaults to `created`, `direction` defaults to `desc`, `per_page` defaults to 30
and is silently capped at 100, pages are linked through the `link` header, and
`since` filters on `updated_at`. GitHub does not document whether `since` is
inclusive, so this mock treats it as strictly "after" (exclusive).

Scenarios add faults (status codes, headers, dropped connections) and events
(issues created or updated while a sync is paging). Nothing here sleeps.
"""
from __future__ import annotations

import copy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

API_VERSION = "2026-03-10"
LEGACY_VERSION = "2022-11-28"


class MockGitHub:
    """Serve one repository's issues from an in-memory list of items."""

    def __init__(self, items, owner="octo-org", repo="widgets", faults=None,
                 events=None, omit_last=False, rate_limit=5000):
        self.owner, self.repo = owner, repo
        self.items = [copy.deepcopy(i) for i in items]
        self.faults = [dict(f, used=0) for f in (faults or [])]
        self.events = list(events or [])
        self.omit_last = omit_last
        self.rate_limit = rate_limit
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        self._server = None
        self._thread = None

    # ---------- lifecycle ----------
    def start(self) -> str:
        mock = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # keep test output clean
                pass

            def do_GET(self):
                mock._handle(self)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    # ---------- request handling ----------
    def _handle(self, h: BaseHTTPRequestHandler):
        with self._lock:
            parts = urlsplit(h.path)
            query = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
            headers = {k.lower(): v for k, v in h.headers.items()}
            index = len(self.requests) + 1
            record = {"index": index, "path": parts.path, "query": query, "headers": headers}
            self.requests.append(record)

            expected_path = f"/repos/{self.owner}/{self.repo}/issues"
            if parts.path != expected_path:
                record["status"] = 404
                return self._send(h, 404, {"message": "Not Found",
                                           "documentation_url": "https://docs.github.com/rest"})

            version = headers.get("x-github-api-version", LEGACY_VERSION)
            if version not in (API_VERSION, LEGACY_VERSION):
                record["status"] = 400
                return self._send(h, 400, {"message": f"Unsupported API version {version}"})

            page = _int(query.get("page"), 1)
            fault = self._match_fault(index, page)
            if fault is not None:
                record["status"] = fault.get("status", "disconnect")
                if fault.get("status") == "disconnect":
                    h.close_connection = True
                    try:
                        h.connection.shutdown(2)
                    except OSError:
                        pass
                    return None
                return self._send(h, fault["status"], fault.get("body", {}),
                                  self._fault_headers(fault))

            body, link = self._page(query, parts.path, version)
            record["status"] = 200
            record["returned_ids"] = [i["id"] for i in body]
            extra = {"link": link} if link else {}
            self._send(h, 200, body, extra)

            # Events fire after the response for request N is built, so they
            # change the data that request N+1 sees.
            for event in self.events:
                if event["after_request"] == index and not event.get("done"):
                    event["action"](self.items)
                    event["done"] = True

    def _match_fault(self, index, page):
        for fault in self.faults:
            when = fault.get("when", {})
            if "request" in when and when["request"] != index:
                continue
            if "page" in when and when["page"] != page:
                continue
            if "min_request" in when and index < when["min_request"]:
                continue
            times = fault.get("times")
            if times is not None and fault["used"] >= times:
                continue
            fault["used"] += 1
            return fault
        return None

    def _fault_headers(self, fault):
        headers = {}
        for key, value in fault.get("headers", {}).items():
            if isinstance(value, str) and value.startswith("now+"):
                value = str(int(time.time()) + int(value[4:]))
            headers[key] = str(value)
        return headers

    def _page(self, query, path, version):
        state = query.get("state", "open")
        sort = query.get("sort", "created")
        direction = query.get("direction", "desc")
        since = query.get("since")
        per_page = min(max(_int(query.get("per_page"), 30), 1), 100)
        page = max(_int(query.get("page"), 1), 1)

        rows = [i for i in self.items if state == "all" or i["state"] == state]
        if since:
            rows = [i for i in rows if i["updated_at"] > since]  # strictly after
        key = {"created": "created_at", "updated": "updated_at", "comments": "comments"}.get(sort, "created_at")
        rows.sort(key=lambda i: (i[key], i["id"]), reverse=(direction != "asc"))

        start = (page - 1) * per_page
        chunk = [self._render(i, version) for i in rows[start:start + per_page]]
        last_page = max(1, -(-len(rows) // per_page))

        def url(p):
            q = dict(query)
            q["page"] = str(p)
            return f"{self.base_url}{path}?{urlencode(q)}"

        links = []
        if page > 1:
            links.append(f'<{url(page - 1)}>; rel="prev"')
        if page < last_page:
            links.append(f'<{url(page + 1)}>; rel="next"')
            if not self.omit_last:
                links.append(f'<{url(last_page)}>; rel="last"')
        if page > 1:
            links.append(f'<{url(1)}>; rel="first"')
        return chunk, ", ".join(links)

    def _render(self, item, version):
        out = copy.deepcopy(item)
        if version == LEGACY_VERSION:
            assignees = out.get("assignees") or []
            out["assignee"] = assignees[0] if assignees else None
        return out

    def _send(self, h, status, body, extra_headers=None):
        payload = json.dumps(body).encode("utf-8")
        h.send_response(status)
        h.send_header("content-type", "application/json; charset=utf-8")
        h.send_header("content-length", str(len(payload)))
        h.send_header("x-github-api-version-selected", API_VERSION)
        base = {
            "x-ratelimit-limit": str(self.rate_limit),
            "x-ratelimit-remaining": str(max(self.rate_limit - len(self.requests), 0)),
            "x-ratelimit-used": str(len(self.requests)),
            "x-ratelimit-reset": str(int(time.time()) + 3600),
            "x-ratelimit-resource": "core",
        }
        base.update({k.lower(): v for k, v in (extra_headers or {}).items()})
        for key, value in base.items():
            h.send_header(key, value)
        h.end_headers()
        h.wfile.write(payload)

    # ---------- helpers for tests ----------
    def issue_requests(self):
        return [r for r in self.requests if r["path"].endswith("/issues")]


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
