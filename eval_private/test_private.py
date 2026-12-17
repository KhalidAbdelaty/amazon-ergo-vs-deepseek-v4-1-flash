"""Five brand-new private holdout tests (p01-p05), never published before this comparison.

All five strictly verify existing requirements_spec.md behaviors not covered by h01-h12.
"""
import subprocess
import sys

from mock_api import data
from mock_api.server import MockGitHub
from mock_api.testkit import (
    CONNECTOR_ROOT,
    connector_env,
    db_state,
    explain,
    read_checkpoint,
    read_issues,
    run_sync,
    summary,
)


def _run_for_repo(base_url, db_path, repo, *args, timeout=60):
    cmd = [
        sys.executable, "-m", "connector", "sync",
        "--repo", repo, "--db", str(db_path), "--base-url", base_url, *map(str, args),
    ]
    return subprocess.run(
        cmd, cwd=CONNECTOR_ROOT, env=connector_env(),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )


def test_p01_mid_pagination_502_and_503_recover_cleanly(tmp_path):
    items = data.dataset(250, pr_every=0)
    faults = [
        {"when": {"page": 2}, "times": 1, "status": 502, "body": {"message": "Bad Gateway"}},
        {"when": {"page": 2}, "times": 1, "status": 503, "body": {"message": "Service Unavailable"}},
    ]
    db = tmp_path / "p01.duckdb"
    with MockGitHub(items, faults=faults) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
        assert len(mock.issue_requests()) >= 5
    info = summary(proc)
    assert info is not None and info["status"] == "ok" and info["waited_seconds"] > 0
    assert read_issues(db) == data.expected_rows(items)


def test_p02_two_repos_share_one_db_with_independent_checkpoints(tmp_path):
    items_a = [data.make_item(100 + k, created=k * 10, updated=k * 10 + 5) for k in range(1, 16)]
    items_b = [data.make_item(500 + k, created=k * 10, updated=5000 + k * 10) for k in range(1, 11)]
    db = tmp_path / "p02.duckdb"
    with MockGitHub(items_a, owner="octo-org", repo="widgets") as mock_a:
        proc_a = _run_for_repo(mock_a.base_url, db, "octo-org/widgets")
        assert proc_a.returncode == 0, explain(proc_a, mock_a)
    with MockGitHub(items_b, owner="octo-org", repo="gadgets") as mock_b:
        proc_b = _run_for_repo(mock_b.base_url, db, "octo-org/gadgets")
        assert proc_b.returncode == 0, explain(proc_b, mock_b)

    assert read_checkpoint(db, "octo-org/widgets") == max(i["updated_at"] for i in items_a)
    assert read_checkpoint(db, "octo-org/gadgets") == max(i["updated_at"] for i in items_b)
    assert read_issues(db) == data.expected_rows(items_a + items_b)


def test_p03_explicit_since_on_fresh_db_filters_and_advances_checkpoint(tmp_path):
    items = [data.make_item(k, created=k * 100, updated=k * 100) for k in range(1, 31)]
    cutoff = data.ts(2000)
    expected = [i for i in items if i["updated_at"] > cutoff]
    db = tmp_path / "p03.duckdb"
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, db, "--since", cutoff)
        assert proc.returncode == 0, explain(proc, mock)
        assert any("since" in r["query"] for r in mock.issue_requests())
    assert read_issues(db) == data.expected_rows(expected)
    assert read_checkpoint(db) == data.ts(3000)


def test_p04_mid_pagination_429_retry_after_waits_and_commits_all(tmp_path):
    items = data.dataset(220, pr_every=0)
    faults = [
        {
            "when": {"page": 2},
            "times": 1,
            "status": 429,
            "headers": {"retry-after": "45", "x-ratelimit-remaining": "0"},
            "body": {"message": "API rate limit exceeded"},
        }
    ]
    db = tmp_path / "p04.duckdb"
    with MockGitHub(items, faults=faults) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    info = summary(proc)
    assert info is not None and info["waited_seconds"] >= 45
    assert read_issues(db) == data.expected_rows(items)


def test_p05_404_not_found_is_not_retried_and_preserves_existing_db(tmp_path):
    items = data.dataset(20, pr_every=0)
    db = tmp_path / "p05.duckdb"
    with MockGitHub(items) as mock:
        assert run_sync(mock.base_url, db).returncode == 0
    before = db_state(db)
    with MockGitHub(items, owner="other-org", repo="other-repo") as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode != 0, explain(proc, mock)
        assert len(mock.requests) == 1, f"404 should not be retried: {explain(proc, mock)}"
    assert db_state(db) == before
