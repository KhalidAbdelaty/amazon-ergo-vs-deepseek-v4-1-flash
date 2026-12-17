## 1. Package structure and command line

Implementation code will stay inside `connector/` and use only Python 3.11’s standard library plus `httpx` and `duckdb`.

```text
connector/
  __init__.py
  __main__.py       # python -m connector entry point
  cli.py            # argument parsing, validation, exit codes, final JSON summary
  github.py         # HTTP client, headers, retries, rate limits, pagination
  sync.py           # lower-bound/checkpoint logic, staging, run orchestration
  db.py             # DuckDB checkpoint reads, schema, transactional merge
  util.py           # timestamps, Link parsing, scaled sleep, shared errors
```

The command will be:

```text
python -m connector sync --repo OWNER/REPO --db PATH
    [--since ISO8601] [--base-url URL] [--max-requests N] [--max-wait SECONDS]
```

Defaults and CLI behavior:

- `--base-url`: `https://api.github.com`; trailing slashes are normalized and an optional base path is preserved.
- `--max-requests`: `50`.
- `--max-wait`: `300` seconds.
- `--repo` must contain exactly one non-empty owner and repository component.
- `--since` must be a full ISO 8601 date-time identifying an instant; it is normalized to UTC. Date-only and malformed values are rejected.
- `GITHUB_TOKEN`: if present in the environment, every API request gets `Authorization: Bearer <value>`. Otherwise no authorization is configured. Ambient netrc authentication will be disabled so it cannot add an unexpected header.
- `CONNECTOR_SLEEP_SCALE`: parsed as a finite, non-negative float, default `1.0`.

Every sync invocation, including runtime and argument failures, will end with one JSON object on stdout. Diagnostics go to stderr. The object contains at least:

- `status`: `"ok"` or `"error"`
- `requests`: actual HTTP attempts, including retries
- `checkpoint`: the post-run checkpoint formatted as `YYYY-MM-DDTHH:MM:SSZ`, or `null`
- `waited_seconds`: unscaled waits actually entered

An optional `error` field will describe failures. Exit code is `0` on success, `1` for runtime failures, and `2` for usage errors.

## 2. HTTP request flow

### Initial request

The connector sends a sequential `GET` to:

```text
{base-url}/repos/{owner}/{repo}/issues
```

Owner and repository path components are URL-quoted.

Initial query parameters:

| Parameter | Value | Purpose |
|---|---|---|
| `state` | `all` | Fetch both open and closed issues |
| `sort` | `created` | Keep updates from reordering the result set |
| `direction` | `asc` | Keep existing positions stable and append newly created issues in normal operation |
| `per_page` | `100` | Use the documented maximum and reduce request usage |
| `since` | Conditional | Omitted for an unbounded full sync; otherwise derived from the logical lower bound as described below |

The initial request does not need an explicit `page=1`; the documented default is used.

Every request, including retries and subsequent pages, sends:

- `Accept: application/vnd.github+json`
- `X-GitHub-Api-Version: 2026-03-10`
- A non-empty `User-Agent`
- `Authorization` only when `GITHUB_TOKEN` is present

The client will use a finite timeout, disable automatic redirects so every HTTP attempt remains under the connector’s request accounting, and make no auxiliary API calls such as `/rate_limit`.

### Pagination

1. A `200` response must contain a JSON array.
2. Parse the response’s `link` header and locate the URL with `rel="next"`.
3. Resolve that URL against the current URL and follow it as supplied, without rebuilding its query string.
4. Stop when there is no `rel="next"`.
5. A repeated next URL is treated as an error rather than allowing an infinite loop.
6. Requests are strictly sequential. Each page gets a fresh retry allowance, but all attempts share the run-wide request cap.

### Response handling

For each array element:

- If the `pull_request` key is present, skip the element entirely, following the bundled documentation. It is neither stored nor allowed to affect the checkpoint.
- Otherwise validate the required issue fields. Nullable `user` and `closed_at` values are handled as SQL `NULL`; missing required values such as `id` or `updated_at` fail the run.
- Parse `created_at`, `updated_at`, and `closed_at` as ISO 8601, convert to UTC, and store naive UTC `datetime` values.
- Stage the normalized row in memory. No DuckDB writes occur during the HTTP phase.

The connector does not use the removed singular `assignee` field or retain any other unrequested fields.

### Why `created`/`asc` is used

Using `sort=updated` would allow an update to move an item across page boundaries and skip an unchanged issue. With `created`/`asc`:

- Updating an issue does not change its position.
- New issues normally append after existing results.
- An older issue entering the `since` result inserts at its fixed creation position.
- Such insertions can cause repeated rows on later pages, but not a forward jump over an unchanged item.

Rows are deduplicated by `id`, so repeated delivery is harmless.

## 3. Checkpoint, incremental sync, and the `since` boundary

### Determining the logical lower bound

At the start of a run:

1. Read `sync_state.last_updated_at` for the exact `OWNER/REPO` string.
2. If a checkpoint exists, it is authoritative and `--since` is ignored.
3. Otherwise, `--since` is the logical lower bound, if supplied.
4. If neither exists, the run is a full sync and no `since` parameter is sent.

The checkpoint is stored per repository in `sync_state`; issue rows are shared by the table’s mandated `id` primary key.

### Safe wire-level `since`

The documentation says “last updated after the given time” but does not define whether equality is included. Sending exactly the checkpoint can therefore lose an issue whose `updated_at` equals it.

For a logical lower bound `L`, the connector will:

- Send `since` as the UTC whole-second representation of `floor_to_second(L) - 1 second`.
- Treat `updated_at >= L` as the logical in-window test.

For example, checkpoint `2026-01-01T00:00:00Z` produces wire `since=2025-12-31T23:59:59Z`, while the logical checkpoint remains `2026-01-01T00:00:00Z`.

This works under either server interpretation:

- A strict “after” server returns items at `L` because the wire bound is earlier.
- An inclusive server may additionally return an item at `L - 1 second`; local filtering prevents that overlap from becoming new out-of-window data.

For a non-PR item returned only because of this overlap:

- It is not inserted as a new row.
- It does not advance the checkpoint.
- If its `id` already exists, it can refresh that row only when its `updated_at` is newer, preserving the “most recent version seen” rule.

The same boundary policy applies to a user-supplied `--since`, so its lower bound is also inclusive without storing items before it.

### Advancing the checkpoint

Let `run_max` be the greatest `updated_at` among non-PR issues that are inside the logical lower bound.

- Pull requests never contribute to `run_max`.
- If there are no such issues, the checkpoint is unchanged.
- If the old checkpoint is null, the new checkpoint is `run_max`.
- Otherwise, the new checkpoint is `max(old_checkpoint, run_max)`.

Thus the checkpoint never moves backwards, and a successful empty or PR-only run leaves it unchanged. It is not set to `--since` when no issues are received.

The checkpoint is also guarded monotonically in SQL when written. On a successful run, the summary reports the resulting checkpoint; on a failed run, it reports the unchanged pre-run checkpoint.

## 4. DuckDB schema and row writes

Logical schema:

| Table | Columns |
|---|---|
| `issues` | `id BIGINT PRIMARY KEY`, `number INTEGER`, `title VARCHAR`, `state VARCHAR`, `user_login VARCHAR`, `comments INTEGER`, `created_at TIMESTAMP`, `updated_at TIMESTAMP`, `closed_at TIMESTAMP` |
| `sync_state` | `repo VARCHAR PRIMARY KEY`, `last_updated_at TIMESTAMP` |

`TIMESTAMP` values are naive UTC. No extra columns are required.

### Reading and writing

- If the database file exists, read the checkpoint through a read-only connection and close it before HTTP work. If `sync_state` does not exist, the checkpoint is null.
- If the database does not exist, do not create it during the HTTP phase.
- Stage normalized issue versions in receive order.

At successful completion, rows are merged by `id`:

- In-window issues use an insert-or-update upsert.
- All stored fields are refreshed from the incoming version.
- An incoming version updates an existing row only when its `updated_at` is newer, or equal to the stored timestamp. Therefore:
  - An older duplicate can never overwrite a newer row.
  - For equal timestamps, the later-received version wins.
- Out-of-window overlap items use update-only behavior for an already-existing `id`; they are never inserted.
- Issues absent from the response are never deleted.

The checkpoint row is inserted or updated only when the rules above require it. The SQL update also prevents a backwards checkpoint.

## 5. Errors, retries, rate limits, caps, and waits

### Retry policy

A logical page request gets the initial attempt plus up to three retries.

| Failure | Behavior |
|---|---|
| HTTP `500`, `502`, `503`, `504` | Retry with exponential backoff |
| Connection/transport errors and timeouts | Retry with exponential backoff |
| Rate-limited `403` or `429` | Wait according to the rate-limit rules below, then retry if budget remains |
| Non-rate-limit `403` | Fail immediately without retrying |
| Other `4xx` | Fail immediately without retrying |
| `3xx`, other non-`200` statuses | Fail immediately |
| Malformed successful response or invalid issue data | Fail the run |

Transient backoff waits are `1`, `2`, and `4` seconds, with no jitter. Rate-limit retries share the same three-retry budget per logical request. There is no sleep after the final failed attempt.

### Rate-limit handling

A `403` is treated as rate-limited when it has a primary rate-limit signal (`x-ratelimit-remaining: 0`), a `retry-after` header, or a rate-limit error message. Other `403` responses are permanent. A `429` is always treated as rate limiting.

Wait calculation:

- **Primary signal:** use `x-ratelimit-reset` as UTC epoch seconds. The wait is `max(0, ceil(reset - time.time()))`. If the reset is missing or unusable, fall back to `retry-after` when valid, otherwise 60 seconds.
- **Secondary signal:** use `retry-after` when valid; otherwise, if `x-ratelimit-remaining` is `0`, use the reset time; otherwise wait at least 60 seconds.
- If primary and secondary indicators are both present, use the longer applicable wait.
- Consecutive secondary-rate-limit retries increase the secondary wait exponentially: 1×, 2×, 4×.

A malformed `retry-after` or reset value uses the conservative fallback rather than retrying immediately.

### Request cap

- Increment `requests` immediately before every HTTP attempt, including retries.
- Before an attempt, if `requests == max_requests` and another attempt is required, fail without sending it.
- Thus exactly `max_requests` requests are allowed; the next required request fails.
- If the cap prevents a retry, no backoff or rate-limit sleep is entered.
- The summary reports the actual number of attempts.

### Wait cap and sleep scaling

Before every wait:

1. Confirm a retry is still allowed by the retry budget and request cap.
2. Compute the required unscaled wait.
3. If it is greater than `max_wait`, fail immediately without sleeping. Equality is allowed.
4. Otherwise add it to `waited_seconds`, then call the single sleep function.

The sleep function is the only place that calls `time.sleep`; it sleeps for:

```text
unscaled_wait * CONNECTOR_SLEEP_SCALE
```

`waited_seconds` remains the unscaled total. A wait rejected by `max_wait` is not included because it was never entered.

## 6. How a failed run leaves DuckDB unchanged

The run is divided into an HTTP/staging phase and a single database commit phase:

1. Read the old checkpoint without modifying the database.
2. Fetch and validate every page, staging rows only in memory.
3. If any HTTP, retry, cap, wait, parsing, or validation failure occurs, stop. No issue or checkpoint writes have happened.
4. On success, open the database read-write and execute, in one explicit transaction:
   - Create the two tables if needed.
   - Apply all staged upserts.
   - Apply the checkpoint change.
   - Commit.
5. If any statement or the commit fails, roll back the entire transaction.

Consequences:

- A failure after several successful pages writes none of those pages.
- A failure during the final merge cannot leave a partial issue set or an advanced checkpoint.
- A failed first run does not create the database schema.
- A failed later run leaves both tables exactly at their pre-run contents.
- The error summary uses the pre-run checkpoint, not a checkpoint computed from uncommitted staged rows.

## 7. How I will check the work

When execution is available, I will use `unittest`, a scripted local HTTP mock, subprocess CLI invocations, and temporary DuckDB files. The mock will record methods, paths, headers, parsed query parameters, request timing, and request counts.

The verification suite will cover:

- **Request contract:** URL construction, base URL with a path, `state=all`, `per_page=100`, stable sort parameters, all required headers, token present/absent, and sequential requests.
- **Pagination:** multiple `Link` pages, termination without `rel="next"`, malformed or repeated next links, and exact request counts.
- **Storage:** exact schema and types, open and closed issues, null users and `closed_at`, UTC timestamp conversion, PR exclusion, duplicate IDs across pages, and newer/older duplicate ordering.
- **Checkpoint behavior:** maximum non-PR `updated_at`, PR-only and empty runs, monotonicity across runs, per-repository state, `--since` ignored after a checkpoint exists, and idempotent reruns.
- **Boundary behavior:** mocks implementing both inclusive and strict interpretations of `since`, issues exactly at `--since` or the checkpoint, and an issue one second before the bound to ensure it is not newly inserted.
- **Paging during mutation:** create and update issues between page requests and verify that every pre-existing unchanged issue is still stored.
- **Retries:** each transient status, connection failures, timeouts, success after one to three retries, and failure after the fourth attempt.
- **Rate limits:** primary `403`, primary and secondary `429`, secondary `403` with `retry-after`, secondary without headers, non-rate-limit `403`, and repeated secondary failures.
- **Caps and waits:** exact request-cap boundary, retries counted against the cap, `max-wait` equality and overflow, no sleep after a rejected wait, and unscaled `waited_seconds` with `CONNECTOR_SLEEP_SCALE=0`.
- **Atomicity:** snapshot `issues` and `sync_state`, fail on page two, on retries, on rate limits, and during database writes, then compare the tables exactly. Also verify a failed first run does not leave a schema behind.
- **CLI/summary:** exit codes, last-line JSON parsing, checkpoint formatting, request counts, and early argument failures.

I have not executed code or tests in this planning step.

## 8. Ambiguities and decisions

| Ambiguity | Decision |
|---|---|
| The opening note says only open issues are listed, but the requirements require open and closed issues and the endpoint documents `state=all`. | Follow the explicit requirement and send `state=all`. |
| “After” does not define equality, and literal `since=checkpoint` cannot guarantee equality under a strict server. | Use a one-second wire overlap while retaining the checkpoint as the logical lower bound. Filter out new out-of-window rows locally. If an exact wire `since=checkpoint` were mandatory, the no-loss requirement would not be satisfiable from the bundled documentation. |
| The API does not document snapshot isolation or tie-breaking for equal `created` values. | Use `created`/`asc`, deduplicate by `id`, and rely on deterministic server ordering for ties. This addresses the stated created/updated-during-paging case. Deletions/transfers or an issue changing after its page has been read are not fully solvable without a stronger contract, such as a run-start watermark or second pass. |
| Retry backoff base, HTTP timeout, and the exact retry count for rate limits are not numerically specified. | Use an initial attempt plus three retries, `1/2/4` transient backoff, a finite HTTP timeout, and the same per-request retry budget for rate limits. |
| Rate-limit responses can have incomplete or overlapping headers. | Use the primary/secondary rules above, conservative 60-second fallback, the longer wait when both apply, and exponential waits for repeated secondary limits. |
| HTTP `301` is listed but redirect behavior is not described. | Treat it as a permanent failure and do not automatically follow it; this avoids untracked requests and sending credentials to an unspecified location. |
| Response date-times can have offsets or fractional seconds, while the CLI summary format has whole-second precision. | Normalize to UTC, preserve fractions in DuckDB, and use conservative whole-second wire/summary formatting. Naive API date-times are interpreted as UTC because the storage contract is UTC. |
| Equal `updated_at` values do not establish which version is newer. | Never allow an older timestamp to overwrite a newer row; for equal timestamps, the later-received version wins. |
| The documentation says PRs are identified by the `pull_request` key but does not discuss a null value under that key. | Follow the documentation literally: presence of the key causes the item to be skipped, with no heuristic based on other fields. |