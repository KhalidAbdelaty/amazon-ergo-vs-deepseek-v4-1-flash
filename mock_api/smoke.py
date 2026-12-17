"""Run the connector once against the local mock and describe what happened.

Used by the agent's run_connector tool: python -m mock_api.smoke <scenario>
Scenarios: "smoke" (75 items, issues and pull requests, open and closed, no
faults) and "empty" (a repository with no issues).
"""
import json
import sys
import tempfile
from pathlib import Path

from mock_api import data
from mock_api.server import MockGitHub
from mock_api.testkit import read_checkpoint, read_issues, run_sync, summary

SCENARIOS = {"smoke": lambda: data.dataset(75), "empty": lambda: []}


def main(name: str):
    items = SCENARIOS[name]()
    db = Path(tempfile.mkdtemp()) / "smoke.duckdb"
    with MockGitHub(items) as mock:
        proc = run_sync(mock.base_url, db)
        requests = [{"status": r.get("status"), "query": r["query"]} for r in mock.issue_requests()]
    rows = read_issues(db)
    print(json.dumps({
        "scenario": name,
        "items_served_by_mock": len(items),
        "exit_code": proc.returncode,
        "summary_line": summary(proc),
        "requests": requests,
        "issues_rows": len(rows),
        "first_rows": rows[:3],
        "checkpoint": read_checkpoint(db),
        "stdout_tail": proc.stdout[-1500:],
        "stderr_tail": proc.stderr[-3000:],
    }, indent=2))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "smoke")
