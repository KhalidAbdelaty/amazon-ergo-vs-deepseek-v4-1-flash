"""Stage 7: run a passing frozen connector twice against pandas-dev/pandas (unauthenticated).

python -m harness.live_run --provider ergo
python -m harness.live_run --provider deepseek
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

import duckdb

from harness import config, llm, sandbox

REPO = "pandas-dev/pandas"
SINCE = "2026-12-10T00:00:00Z"  # 7 days prior to Dec 17, 2026
MAX_REQUESTS = 30


def gate_passed(provider: str):
    path = config.provider_artifacts(provider) / "eval" / "final.json"
    if not path.exists():
        return False, "no hidden-test report for the final connector"
    gate = json.loads(path.read_text(encoding="utf-8"))["gate"]
    return gate["passed"], "essential hidden tests " + ("passed" if gate["passed"] else "failed")


def inspect(db):
    con = duckdb.connect(str(db), read_only=True)
    con.execute("SET TimeZone = 'UTC'")
    total, distinct = con.execute("SELECT COUNT(*), COUNT(DISTINCT id) FROM issues").fetchone()
    by_state = con.execute("SELECT state, COUNT(*) AS issues FROM issues GROUP BY state ORDER BY state").fetchall()
    span = con.execute(
        "SELECT strftime(MIN(CAST(updated_at AS TIMESTAMP)), '%Y-%m-%dT%H:%M:%SZ'), "
        "strftime(MAX(CAST(updated_at AS TIMESTAMP)), '%Y-%m-%dT%H:%M:%SZ') FROM issues"
    ).fetchone()
    checkpoint = con.execute(
        "SELECT strftime(CAST(last_updated_at AS TIMESTAMP), '%Y-%m-%dT%H:%M:%SZ') "
        "FROM sync_state WHERE repo = ?",
        [REPO],
    ).fetchone()
    con.close()
    return {
        "rows": total,
        "distinct_ids": distinct,
        "by_state": dict(by_state),
        "updated_at_min": span[0],
        "updated_at_max": span[1],
        "checkpoint": checkpoint[0] if checkpoint else None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True, choices=sorted(config.PROVIDERS))
    args = parser.parse_args()
    provider = args.provider

    art = config.provider_artifacts(provider)
    out = art / "live"
    out.mkdir(parents=True, exist_ok=True)

    ok, why = gate_passed(provider)
    if not ok:
        print(f"[{provider}] Live run withheld: {why}.")
        (out / "live_run.json").write_text(json.dumps({"ran": False, "reason": why}, indent=2), encoding="utf-8")
        return

    req_before = len(llm.logged_requests(provider))
    run_dir = sandbox.prepare(
        config.provider_runs(provider) / "live",
        {"connector": art / "final" / "connector"},
    )
    env_extra = {"SANDBOX_ALLOW_HOSTS": "api.github.com"}
    if os.environ.get("GITHUB_TOKEN"):
        print(f"[{provider}] GITHUB_TOKEN is set in shell; live_run ignores it and runs unauthenticated.")

    runs = []
    for n in (1, 2):
        cmd_args = [
            "-m", "connector", "sync",
            "--repo", REPO, "--db", "pandas.duckdb",
            "--since", SINCE, "--max-requests", str(MAX_REQUESTS),
        ]
        env = sandbox.scrubbed_env(run_dir) | env_extra
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, *cmd_args],
            cwd=run_dir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
        )
        seconds = round(time.perf_counter() - t0, 2)
        last = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
        state = inspect(run_dir / "pandas.duckdb") if proc.returncode == 0 else None
        runs.append({
            "run": n,
            "started_utc": started.isoformat(timespec="seconds"),
            "exit_code": proc.returncode,
            "seconds": seconds,
            "summary_line": last,
            "db": state,
            "stderr_tail": proc.stderr[-800:],
        })
        print(f"[{provider}] run {n}: exit={proc.returncode} in {seconds}s | summary: {last}")
        if state:
            print(
                f"  rows={state['rows']} distinct_ids={state['distinct_ids']} "
                f"checkpoint={state['checkpoint']} by_state={state['by_state']}"
            )
        if proc.returncode != 0:
            print(proc.stderr[-800:])
            break

    hosts_file = run_dir / "tmp" / "hosts.log"
    hosts = sorted(set(hosts_file.read_text(encoding="utf-8").split())) if hosts_file.exists() else []
    req_after = len(llm.logged_requests(provider))
    report = {
        "provider": provider,
        "ran": True,
        "repo": REPO,
        "since": SINCE,
        "max_requests": MAX_REQUESTS,
        "github_token_used": False,
        "runs": runs,
        "hosts_contacted": hosts,
        "model_requests_during_live_runs": req_after - req_before,
    }
    print(f"[{provider}] Hosts contacted: {hosts} | Model calls during live runs: {req_after - req_before}")
    (out / "live_run.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if (run_dir / "pandas.duckdb").exists():
        shutil.copy2(run_dir / "pandas.duckdb", out / "pandas.duckdb")


if __name__ == "__main__":
    main()
