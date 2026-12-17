"""Writer-built reference connector. Used only to check that the mock API and
both test suites are correct before the experiment. Never shown to the agent."""
import argparse, json, os, re, sys, time
from datetime import datetime, timedelta, timezone

import duckdb
import httpx

API_VERSION = "2026-03-10"
TRANSIENT = {500, 502, 503, 504}


class SyncError(Exception):
    pass


class Client:
    def __init__(self, base_url, max_requests, max_wait):
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION,
                   "User-Agent": "issues-connector-reference"}
        if os.environ.get("GITHUB_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
        self.http = httpx.Client(base_url=base_url, headers=headers, timeout=30)
        self.max_requests, self.max_wait = max_requests, max_wait
        self.requests, self.waited = 0, 0.0
        self.scale = float(os.environ.get("CONNECTOR_SLEEP_SCALE", "1.0"))

    def sleep(self, seconds):
        if seconds > self.max_wait:
            raise SyncError(f"required wait {seconds:.0f}s exceeds --max-wait {self.max_wait}")
        self.waited += seconds
        time.sleep(seconds * self.scale)

    def get(self, url, params=None):
        transient_attempts, limit_attempts = 0, 0
        while True:
            if self.requests >= self.max_requests:
                raise SyncError("request cap reached")
            self.requests += 1
            try:
                resp = self.http.get(url, params=params)
            except httpx.TransportError as exc:
                transient_attempts += 1
                if transient_attempts > 3:
                    raise SyncError(f"network error: {exc}")
                self.sleep(2 ** transient_attempts)
                continue
            if resp.status_code == 200:
                return resp
            if resp.status_code in TRANSIENT:
                transient_attempts += 1
                if transient_attempts > 3:
                    raise SyncError(f"HTTP {resp.status_code} after retries")
                self.sleep(2 ** transient_attempts)
                continue
            if resp.status_code in (403, 429):
                h = resp.headers
                msg = resp.text.lower()
                if "retry-after" in h:
                    wait = float(h["retry-after"])
                elif h.get("x-ratelimit-remaining") == "0":
                    wait = max(0.0, float(h.get("x-ratelimit-reset", time.time())) - time.time()) + 1
                elif resp.status_code == 429 or "rate limit" in msg:
                    wait = 60.0 * (2 ** limit_attempts)
                else:
                    raise SyncError(f"HTTP 403: {resp.text[:200]}")
                limit_attempts += 1
                if limit_attempts > 5:
                    raise SyncError("rate limited too many times")
                self.sleep(wait)
                continue
            raise SyncError(f"HTTP {resp.status_code}: {resp.text[:200]}")


def next_link(header):
    for part in (header or "").split(","):
        m = re.match(r'\s*<([^>]+)>;\s*rel="next"', part)
        if m:
            return m.group(1)
    return None


def parse_ts(value):
    return None if value is None else datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def fmt(dt):
    return None if dt is None else dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def sync(args):
    con = duckdb.connect(args.db)
    con.execute("""CREATE TABLE IF NOT EXISTS issues (id BIGINT PRIMARY KEY, number INTEGER, title VARCHAR,
        state VARCHAR, user_login VARCHAR, comments INTEGER, created_at TIMESTAMP, updated_at TIMESTAMP,
        closed_at TIMESTAMP)""")
    con.execute("CREATE TABLE IF NOT EXISTS sync_state (repo VARCHAR PRIMARY KEY, last_updated_at TIMESTAMP)")
    row = con.execute("SELECT last_updated_at FROM sync_state WHERE repo = ?", [args.repo]).fetchone()
    checkpoint = row[0] if row else None
    since = checkpoint - timedelta(seconds=1) if checkpoint else parse_ts(args.since)
    client = Client(args.base_url, args.max_requests, args.max_wait)
    params = {"state": "all", "sort": "updated", "direction": "desc", "per_page": 100}
    if since:
        params["since"] = fmt(since)
    seen = {}
    url = f"/repos/{args.repo}/issues"
    try:
        while url:
            resp = client.get(url, params=params)
            params = None
            for item in resp.json():
                if "pull_request" in item:
                    continue
                prev = seen.get(item["id"])
                if prev is None or item["updated_at"] >= prev["updated_at"]:
                    seen[item["id"]] = item
            url = next_link(resp.headers.get("link"))
    except SyncError as exc:
        print(json.dumps({"status": "error", "error": str(exc), "requests": client.requests,
                          "checkpoint": fmt(checkpoint), "waited_seconds": client.waited}))
        return 1
    new_cp = checkpoint
    if seen:
        top = max(parse_ts(i["updated_at"]) for i in seen.values())
        new_cp = top if checkpoint is None or top > checkpoint else checkpoint
    con.execute("BEGIN TRANSACTION")
    try:
        for i in seen.values():
            con.execute("INSERT OR REPLACE INTO issues VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                i["id"], i["number"], i["title"], i["state"], (i["user"] or {}).get("login"),
                i["comments"], parse_ts(i["created_at"]), parse_ts(i["updated_at"]), parse_ts(i["closed_at"])])
        if new_cp is not None:
            con.execute("INSERT OR REPLACE INTO sync_state VALUES (?, ?)", [args.repo, new_cp])
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    con.close()
    print(json.dumps({"status": "ok", "requests": client.requests, "checkpoint": fmt(new_cp),
                      "waited_seconds": client.waited, "issues": len(seen)}))
    return 0


def main():
    p = argparse.ArgumentParser(prog="connector")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync")
    s.add_argument("--repo", required=True)
    s.add_argument("--db", required=True)
    s.add_argument("--since")
    s.add_argument("--base-url", default="https://api.github.com")
    s.add_argument("--max-requests", type=int, default=50)
    s.add_argument("--max-wait", type=float, default=300)
    sys.exit(sync(p.parse_args()))


main()
