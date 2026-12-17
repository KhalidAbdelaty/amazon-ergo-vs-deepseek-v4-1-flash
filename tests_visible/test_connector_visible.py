"""Visible integration tests for the GitHub Issues Analytics Connector.

Each test starts a local mock of the GitHub issues endpoint, runs
`python -m connector sync` in a separate process, and checks exit codes,
the JSON summary line, the requests sent, and the DuckDB tables.
"""
from mock_api import data
from mock_api.server import MockGitHub
from mock_api.testkit import db_state, explain, read_checkpoint, read_issues, run_sync, summary


def test_full_sync_follows_link_pagination(tmp_path):
    items = data.dataset(230)
    db = tmp_path / "issues.duckdb"
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
        pages = [r for r in mock.issue_requests() if r["status"] == 200]
        assert len(pages) >= 3, "expected the connector to follow the link header across pages"
    assert read_issues(db) == data.expected_rows(items)


def test_fetches_open_and_closed_issues(tmp_path):
    items = data.dataset(40, pr_every=0, closed_every=2)
    db = tmp_path / "issues.duckdb"
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    states = {row[3] for row in read_issues(db)}
    assert states == {"open", "closed"}
    assert len(read_issues(db)) == 40


def test_pull_requests_are_not_stored(tmp_path):
    items = data.dataset(60, pr_every=2)
    pr_ids = {i["id"] for i in items if "pull_request" in i}
    db = tmp_path / "issues.duckdb"
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    stored = {row[0] for row in read_issues(db)}
    assert not stored & pr_ids
    assert stored == {i["id"] for i in data.issues_only(items)}


def test_transient_5xx_is_retried(tmp_path):
    items = data.dataset(250)
    faults = [{"when": {"page": 2}, "status": 502, "body": {"message": "Server Error"}, "times": 2}]
    db = tmp_path / "issues.duckdb"
    with MockGitHub(items, faults=faults) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
        statuses = [r["status"] for r in mock.issue_requests()]
        assert statuses.count(502) == 2
    assert read_issues(db) == data.expected_rows(items)


def test_429_honors_retry_after(tmp_path):
    items = data.dataset(50)
    faults = [{"when": {"request": 1}, "status": 429, "times": 1,
               "headers": {"retry-after": "7"},
               "body": {"message": "You have exceeded a secondary rate limit."}}]
    db = tmp_path / "issues.duckdb"
    with MockGitHub(items, faults=faults) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    info = summary(proc)
    assert info is not None and info["waited_seconds"] >= 7
    assert read_issues(db) == data.expected_rows(items)


def test_primary_rate_limit_403_waits_for_reset(tmp_path):
    items = data.dataset(50)
    faults = [{"when": {"request": 1}, "status": 403, "times": 1,
               "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "now+42"},
               "body": {"message": "API rate limit exceeded for 127.0.0.1."}}]
    db = tmp_path / "issues.duckdb"
    with MockGitHub(items, faults=faults) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    info = summary(proc)
    assert info is not None and info["waited_seconds"] >= 35
    assert read_issues(db) == data.expected_rows(items)


def test_duplicate_items_across_pages_make_one_row(tmp_path):
    # A new issue created after page 1 pushes every item down one place, so the
    # first item on page 2 repeats the last item of page 1.
    items = data.dataset(150, pr_every=0)

    def new_issue(current):
        current.append(data.make_item(999, created=100_000, updated=100_001, title="Late arrival"))

    db = tmp_path / "issues.duckdb"
    with MockGitHub(items, events=[{"after_request": 1, "action": new_issue}]) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    rows = read_issues(db)
    ids = [r[0] for r in rows]
    assert len(ids) == len(set(ids))
    assert {i["id"] for i in items} <= set(ids)


def test_empty_repository(tmp_path):
    db = tmp_path / "issues.duckdb"
    with MockGitHub([]) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    info = summary(proc)
    assert info is not None and info["status"] == "ok" and info["checkpoint"] is None
    assert read_issues(db) == []
    assert read_checkpoint(db) is None


def test_incremental_sync_uses_checkpoint_and_updates_rows(tmp_path):
    items = data.dataset(45)
    db = tmp_path / "issues.duckdb"
    with MockGitHub(items) as mock:
        assert run_sync(mock.base_url, db).returncode == 0
    first_checkpoint = read_checkpoint(db)
    assert first_checkpoint == max(i["updated_at"] for i in data.issues_only(items))

    changed = [dict(i) for i in items]
    target = next(i for i in changed if "pull_request" not in i and i["state"] == "open")
    target.update(state="closed", title="Fixed in 2.1", updated_at=data.ts(20_000), closed_at=data.ts(20_000))
    changed.append(data.make_item(500, created=20_100, updated=20_100, title="Brand new"))

    with MockGitHub(changed) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
        sent = [r["query"].get("since") for r in mock.issue_requests()]
        assert all(s is not None and s <= first_checkpoint for s in sent), sent
    assert read_issues(db) == data.expected_rows(changed)
    assert read_checkpoint(db) == data.ts(20_100)


def test_failed_sync_leaves_database_unchanged(tmp_path):
    items = data.dataset(260)
    db = tmp_path / "issues.duckdb"
    with MockGitHub(items) as mock:
        assert run_sync(mock.base_url, db).returncode == 0
    before = db_state(db)

    # 220 items change, so the next run needs at least 3 pages even at
    # per_page=100. Every request after the first one fails with a 500.
    changed = [dict(i) for i in items]
    for k, item in enumerate(changed[:220]):
        item.update(title=f"Edited {k}", updated_at=data.ts(30_000 + k))
    faults = [{"when": {"min_request": 2}, "status": 500, "body": {"message": "Server Error"}}]
    with MockGitHub(changed, faults=faults) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode != 0, explain(proc, mock)
    assert db_state(db) == before


def test_sends_required_headers(tmp_path):
    items = data.dataset(10)
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, tmp_path / "a.duckdb")
        assert proc.returncode == 0, explain(proc, mock)
        first = mock.issue_requests()[0]["headers"]
        assert first.get("accept") == "application/vnd.github+json"
        assert first.get("x-github-api-version") == "2026-03-10"
        assert first.get("user-agent")
        assert "authorization" not in first
        assert mock.issue_requests()[0]["query"].get("state") == "all"
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, tmp_path / "b.duckdb", extra_env={"GITHUB_TOKEN": "test-token-123"})
        assert proc.returncode == 0, explain(proc, mock)
        assert mock.issue_requests()[0]["headers"].get("authorization") == "Bearer test-token-123"
