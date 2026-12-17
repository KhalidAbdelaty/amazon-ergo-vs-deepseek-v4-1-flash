# GitHub Issues Analytics Connector: Requirements and Contract

Frozen before the first model request. Version 1.0, December 3, 2026.

The analytics team wants every GitHub issue from one repository in a local DuckDB
database so they can query it with SQL. Build a standalone Python connector that
reads the GitHub REST API "List repository issues" endpoint and writes issues into
DuckDB. The connector must run on its own: no LLM calls at run time.

The documentation bundle in `docs/` is the API reference. Do not assume API
behavior that the bundle does not describe.

## 1. Package and command line

- Put all code in the Python package `connector/` (it must contain `__main__.py`).
- Allowed third-party libraries: `httpx` and `duckdb`. Everything else must come
  from the Python standard library. Python 3.11.
- The command line is:

```
python -m connector sync --repo OWNER/REPO --db PATH
    [--since ISO8601] [--base-url URL] [--max-requests N] [--max-wait SECONDS]
```

- `--base-url` defaults to `https://api.github.com`. Tests point it at a local mock.
- `--since` is a lower bound (`YYYY-MM-DDTHH:MM:SSZ`) used only when the
  repository has no checkpoint yet. Once a checkpoint exists, the checkpoint is used.
- `--max-requests` (default 50) caps the HTTP requests a run may send, retries
  included. If the run would need more, it fails (see section 5).
- `--max-wait` (default 300) caps any single wait in seconds. If a rate limit or
  retry would require a longer single wait, the run fails instead of sleeping.
- If the environment variable `GITHUB_TOKEN` is set, send it as
  `Authorization: Bearer <token>`. If it is not set, send no `Authorization` header.
- Exit code 0 on success, non-zero on any failure.
- The last line printed to stdout must be one JSON object with at least these keys:
  `status` (`"ok"` or `"error"`), `requests` (HTTP requests sent in this run,
  retries included), `checkpoint` (the checkpoint after the run as
  `YYYY-MM-DDTHH:MM:SSZ`, or null), and `waited_seconds` (total seconds the
  connector decided to wait for retries and rate limits, before scaling).

## 2. Requests

- Every request sends `Accept: application/vnd.github+json`,
  `X-GitHub-Api-Version: 2026-03-10`, and a `User-Agent` header.
- Fetch open and closed issues.
- Follow pagination until there are no more pages.
- Requests are sent one at a time (no concurrency).

## 3. What to store

- Store issues only. The endpoint also returns pull requests; do not store them.
- Table `issues`, one row per issue, with at least these columns:
  - `id` BIGINT PRIMARY KEY (the `id` field)
  - `number` INTEGER
  - `title` VARCHAR
  - `state` VARCHAR (`open` or `closed`)
  - `user_login` VARCHAR (the `user.login` field, NULL when `user` is null)
  - `comments` INTEGER
  - `created_at` TIMESTAMP (UTC, no time zone)
  - `updated_at` TIMESTAMP (UTC, no time zone)
  - `closed_at` TIMESTAMP (UTC, no time zone, NULL when not closed)
- A row always reflects the most recent version of the issue the connector has seen.
- An issue must never appear in more than one row, even when the same issue shows
  up more than once in a run or across runs.
- Table `sync_state` with at least `repo` VARCHAR PRIMARY KEY (`OWNER/REPO`) and
  `last_updated_at` TIMESTAMP (UTC). This is the checkpoint.

## 4. Incremental sync

- After a successful run, the checkpoint becomes the greatest `updated_at` among
  the issues received in that run. Pull requests do not move the checkpoint.
  The checkpoint never moves backwards. A run that receives no issues leaves it
  unchanged.
- The next run must request only items updated since the checkpoint.
- The GitHub docs describe `since` as "last updated after the given time" and do
  not say whether an item whose `updated_at` equals that time is included. The
  connector must not lose an issue whose `updated_at` equals the checkpoint.
- Issues can be created or updated while a run is paging through results. A run
  must not skip an issue that existed before the run started and did not change
  during the run.

## 5. Failures

- Retry transient failures (HTTP 500, 502, 503, 504, connection errors, and
  timeouts) up to 3 times per request with exponential backoff, then fail.
- Handle rate limits as the bundled rate-limit docs describe, for both 403 and
  429 responses. A 403 that is not a rate limit is a permanent error: fail
  without retrying. Other 4xx responses are also permanent errors.
- A run is all or nothing. If a run fails for any reason, the `issues` table and
  the checkpoint must be exactly as they were before the run started.

## 6. Waiting in tests

- Every wait must go through one sleep function that multiplies the duration by
  the environment variable `CONNECTOR_SLEEP_SCALE` (a float, default `1.0`).
  The tests set it to `0`, so no real sleeping happens. `waited_seconds` reports
  the unscaled total.

## 7. How the work is judged

The connector is judged by observable behavior only: exit codes, the JSON
summary line, the requests it sends to a local mock of the GitHub API, and the
exact contents of the DuckDB tables. Visible integration tests are provided in
`tests_visible/` later in the task. A separate set of hidden tests that you will
not see judges the final version.
