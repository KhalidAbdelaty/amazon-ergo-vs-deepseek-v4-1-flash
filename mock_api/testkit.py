"""Helpers shared by the visible tests and the hidden evaluator.

The connector always runs as a separate process with a scrubbed environment:
no AWS or GitHub credentials, and CONNECTOR_SLEEP_SCALE=0 so retries are instant.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import duckdb

# The folder that contains the `connector/` package under test.
CONNECTOR_ROOT = Path(os.environ.get("CONNECTOR_ROOT", Path(__file__).resolve().parents[1]))
REPO = "octo-org/widgets"
SAFE_ENV_KEYS = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP",
                 "TMPDIR", "HOME", "USERPROFILE", "LANG", "PYTHONPATH", "PYTHONIOENCODING")


def connector_env(extra=None):
    env = {k: v for k, v in os.environ.items()
           if k in SAFE_ENV_KEYS or k.startswith("SANDBOX_")}
    env["CONNECTOR_SLEEP_SCALE"] = "0"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra or {})
    return env


def run_sync(base_url, db_path, *args, extra_env=None, timeout=60):
    """Run `python -m connector sync` once and return the CompletedProcess."""
    cmd = [sys.executable, "-m", "connector", "sync", "--repo", REPO,
           "--db", str(db_path), "--base-url", base_url, *map(str, args)]
    return subprocess.run(cmd, cwd=CONNECTOR_ROOT, env=connector_env(extra_env),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def summary(proc):
    """The JSON object on the last non-empty stdout line, or None."""
    for line in reversed(proc.stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                return None
        if line:
            return None
    return None


def _ts(col):
    return f"strftime(CAST({col} AS TIMESTAMP), '%Y-%m-%dT%H:%M:%SZ')"


def read_issues(db_path):
    """Sorted issue rows in the same shape as mock_api.data.expected_rows()."""
    if not Path(db_path).exists():
        return []
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        con.execute("SET TimeZone = 'UTC'")
        tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
        if "issues" not in tables:
            return []
        rows = con.execute(
            f"SELECT id, number, title, state, user_login, comments, {_ts('created_at')}, "
            f"{_ts('updated_at')}, {_ts('closed_at')} FROM issues ORDER BY id"
        ).fetchall()
        return sorted(tuple(r) for r in rows)
    finally:
        con.close()


def read_checkpoint(db_path, repo=REPO):
    if not Path(db_path).exists():
        return None
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        con.execute("SET TimeZone = 'UTC'")
        tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
        if "sync_state" not in tables:
            return None
        row = con.execute(f"SELECT {_ts('last_updated_at')} FROM sync_state WHERE repo = ?",
                          [repo]).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def db_state(db_path):
    """Everything an all-or-nothing check compares: rows plus checkpoint."""
    return read_issues(db_path), read_checkpoint(db_path)


def explain(proc, mock=None):
    """Short failure context for assertion messages."""
    parts = [f"exit={proc.returncode}", "stdout tail:", proc.stdout[-1500:], "stderr tail:", proc.stderr[-2500:]]
    if mock is not None:
        parts.append("requests: " + "; ".join(
            f"#{r['index']} {r.get('status')} {r['query']}" for r in mock.requests[:40]))
    return "\n".join(parts)
