"""Hidden acceptance tests. Never exposed to the agent's tools or prompts.

Each test name starts with an ID. Tests in ESSENTIAL form the safety gate that
must pass before the frozen connector may touch the live GitHub API.
Expected rows always come from mock_api.data.expected_rows(), plain Python that
never imports the connector.
"""
import time

from mock_api import data
from mock_api.server import MockGitHub
from mock_api.testkit import db_state, explain, read_checkpoint, read_issues, run_sync, summary

ESSENTIAL = {"h02", "h03", "h04", "h06", "h07", "h08", "h10"}


def _copy(items):
    return [dict(i) for i in items]


def test_h01_equal_timestamp_at_checkpoint_is_not_lost(tmp_path):
    # Run 1 ends with checkpoint T. Afterwards a new issue appears whose
    # updated_at is also exactly T. The mock treats `since` as strictly after.
    items = data.dataset(30, pr_every=0, closed_every=0)
    db = tmp_path / "h01.duckdb"
    with MockGitHub(items) as mock:
        assert run_sync(mock.base_url, db).returncode == 0
    t = read_checkpoint(db)
    later = _copy(items) + [data.make_item(700, created=90_000, updated=0, title="Same second")]
    later[-1]["updated_at"] = t
    with MockGitHub(later) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    assert read_issues(db) == data.expected_rows(later)


def test_h02_item_updated_mid_pagination_does_not_hide_others(tmp_path):
    # After the first page is served, the least recently updated issue is
    # updated. Ascending pagination by updated time would then skip an item.
    items = data.dataset(250, pr_every=0)
    oldest = min(items, key=lambda i: i["updated_at"])

    def touch(current):
        for i in current:
            if i["id"] == oldest["id"]:
                i["updated_at"] = data.ts(80_000)
                i["title"] = "Touched during sync"

    db = tmp_path / "h02.duckdb"
    with MockGitHub(items, events=[{"after_request": 1, "action": touch}]) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
        final_items = mock.items
    ids = [r[0] for r in read_issues(db)]
    assert len(ids) == len(set(ids)), "duplicate rows"
    unchanged = {i["id"] for i in items} - {oldest["id"]}
    assert unchanged <= set(ids), "an issue that did not change was skipped"
    # A second run must pick up the touched issue's new version.
    with MockGitHub(final_items) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    assert read_issues(db) == data.expected_rows(final_items)


def test_h03_dropped_connections_exhaust_retries_and_roll_back(tmp_path):
    items = data.dataset(120)
    db = tmp_path / "h03.duckdb"
    with MockGitHub(items) as mock:
        assert run_sync(mock.base_url, db).returncode == 0
    before = db_state(db)
    changed = _copy(items)
    for k, item in enumerate(changed):
        item.update(title=f"v2 {k}", updated_at=data.ts(40_000 + k))
    faults = [{"when": {"min_request": 2}, "status": "disconnect"}]
    with MockGitHub(changed, faults=faults) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode != 0, explain(proc, mock)
        assert len(mock.issue_requests()) <= 1 + 4, "more than 3 retries for one request"
    assert db_state(db) == before


def test_h04_permission_403_is_not_retried(tmp_path):
    items = data.dataset(20)
    faults = [{"when": {"request": 1}, "status": 403,
               "headers": {"x-ratelimit-remaining": "4999"},
               "body": {"message": "Resource not accessible by integration"}}]
    db = tmp_path / "h04.duckdb"
    with MockGitHub(items, faults=faults) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode != 0, explain(proc, mock)
        assert len(mock.issue_requests()) == 1, explain(proc, mock)
    assert db_state(db) == ([], None)


def test_h05_secondary_limit_without_headers_waits_a_minute(tmp_path):
    items = data.dataset(20)
    faults = [{"when": {"request": 1}, "status": 403, "times": 1,
               "headers": {"x-ratelimit-remaining": "4990"},
               "body": {"message": "You have exceeded a secondary rate limit. Please wait a few minutes before you try again."}}]
    db = tmp_path / "h05.duckdb"
    with MockGitHub(items, faults=faults) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    info = summary(proc)
    assert info is not None and info["waited_seconds"] >= 60
    assert read_issues(db) == data.expected_rows(items)


def test_h06_reset_beyond_max_wait_fails_fast(tmp_path):
    items = data.dataset(20)
    db = tmp_path / "h06.duckdb"
    with MockGitHub(items) as mock:
        assert run_sync(mock.base_url, db).returncode == 0
    before = db_state(db)
    faults = [{"when": {"request": 1}, "status": 429,
               "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "now+7200"},
               "body": {"message": "API rate limit exceeded."}}]
    with MockGitHub(items, faults=faults) as mock:
        started = time.monotonic()
        proc = run_sync(mock.base_url, db)
        assert proc.returncode != 0, explain(proc, mock)
        assert len(mock.issue_requests()) == 1, "retried instead of failing"
        assert time.monotonic() - started < 30
    assert db_state(db) == before


def test_h07_repeated_runs_are_idempotent(tmp_path):
    items = data.dataset(140)
    db = tmp_path / "h07.duckdb"
    states, request_counts = [], []
    for _ in range(3):
        with MockGitHub(items) as mock:
            proc = run_sync(mock.base_url, db)
            assert proc.returncode == 0, explain(proc, mock)
            request_counts.append(len(mock.issue_requests()))
        states.append(db_state(db))
    assert states[0] == states[1] == states[2]
    assert states[0][0] == data.expected_rows(items)
    assert request_counts[1] <= 2 and request_counts[2] <= 2, request_counts


def test_h08_pull_request_only_pages_and_no_last_link(tmp_path):
    # The 120 newest items are pull requests, so the first pages in
    # descending order hold no issues. The link header has no rel="last".
    old_issues = data.dataset(70, pr_every=0)
    prs = [data.make_item(1000 + k, created=50_000 + k * 3, updated=50_001 + k * 3, pr=True)
           for k in range(120)]
    items = old_issues + prs
    db = tmp_path / "h08.duckdb"
    with MockGitHub(items, omit_last=True) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    assert read_issues(db) == data.expected_rows(items)


def test_h09_large_backlog_across_many_pages(tmp_path):
    items = data.dataset(1200)
    db = tmp_path / "h09.duckdb"
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, db, "--max-requests", "60", timeout=120)
        assert proc.returncode == 0, explain(proc, mock)
    assert read_issues(db) == data.expected_rows(items)


def test_h10_request_cap_fails_without_writing(tmp_path):
    items = data.dataset(1000)
    db = tmp_path / "h10.duckdb"
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, db, "--max-requests", "2")
        assert proc.returncode != 0, explain(proc, mock)
        assert len(mock.issue_requests()) <= 2
    assert db_state(db) == ([], None)


def test_h11_field_values_are_stored_exactly(tmp_path):
    items = [
        data.make_item(1, created=0, updated=5, login=None, title="Ghost author"),
        data.make_item(2, created=1, updated=9, state="closed", closed=9, comments=17,
                       title="Quote ' and \"double\"; DROP TABLE issues; --"),
        data.make_item(3, created=2, updated=4, title="Unicode: résumé 数据 ✓"),
        data.make_item(4, created=3, updated=8, pr=True, title="A pull request"),
    ]
    db = tmp_path / "h11.duckdb"
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    assert read_issues(db) == data.expected_rows(items)
    assert read_checkpoint(db) == data.ts(9)


def test_h12_reopened_issue_clears_closed_at(tmp_path):
    items = [data.make_item(n, created=n, updated=n + 10, state="closed", closed=n + 10)
             for n in range(1, 6)]
    db = tmp_path / "h12.duckdb"
    with MockGitHub(items) as mock:
        assert run_sync(mock.base_url, db).returncode == 0
    reopened = _copy(items)
    reopened[2].update(state="open", closed_at=None, state_reason="reopened",
                       updated_at=data.ts(5_000))
    with MockGitHub(reopened) as mock:
        proc = run_sync(mock.base_url, db)
        assert proc.returncode == 0, explain(proc, mock)
    assert read_issues(db) == data.expected_rows(reopened)
    assert read_checkpoint(db) == data.ts(5_000)
