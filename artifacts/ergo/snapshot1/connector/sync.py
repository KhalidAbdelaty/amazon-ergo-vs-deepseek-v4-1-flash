"""Orchestration for one GitHub issue sync run."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

from .db import IssueRow, apply_success, read_checkpoint
from .github import GitHubClient, describe_url, next_link
from .util import (
    ConnectorError,
    RunStats,
    conservative_since,
    parse_datetime,
    validate_repo,
)


class ResponseError(ConnectorError):
    """A successful HTTP response did not match the documented schema."""


def parse_since_argument(value: str) -> datetime:
    if not isinstance(value, str) or not re.match(
        r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", value
    ):
        raise ConnectorError("--since must be an ISO 8601 date-time")
    try:
        return parse_datetime(value, field="--since")
    except ValueError as exc:
        raise ConnectorError(str(exc)) from exc


def _required_int(payload: dict, field: str, issue_id: object) -> int:
    value = payload.get(field)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ResponseError(f"issue {issue_id!r} has invalid {field}")
    return value


def issue_from_payload(payload: object) -> Optional[Tuple[int, IssueRow]]:
    """Convert an API item to a row, returning None for pull requests."""

    if not isinstance(payload, dict):
        raise ResponseError("issue list contains a non-object item")
    if "pull_request" in payload:
        return None

    raw_id = payload.get("id")
    if not isinstance(raw_id, int) or isinstance(raw_id, bool):
        raise ResponseError("issue has a missing or invalid id")
    number = _required_int(payload, "number", raw_id)
    title = payload.get("title")
    if not isinstance(title, str):
        raise ResponseError(f"issue {raw_id} has invalid title")
    state = payload.get("state")
    if not isinstance(state, str):
        raise ResponseError(f"issue {raw_id} has invalid state")
    comments = _required_int(payload, "comments", raw_id)

    user = payload.get("user")
    if user is None:
        user_login = None
    elif isinstance(user, dict):
        user_login = user.get("login")
        if not isinstance(user_login, str):
            raise ResponseError(f"issue {raw_id} has invalid user.login")
    else:
        raise ResponseError(f"issue {raw_id} has invalid user")

    try:
        created_at = parse_datetime(payload.get("created_at"), field="created_at")
        updated_at = parse_datetime(payload.get("updated_at"), field="updated_at")
    except ValueError as exc:
        raise ResponseError(f"issue {raw_id}: {exc}") from exc
    raw_closed_at = payload.get("closed_at")
    try:
        closed_at = (
            None
            if raw_closed_at is None
            else parse_datetime(raw_closed_at, field="closed_at")
        )
    except ValueError as exc:
        raise ResponseError(f"issue {raw_id}: {exc}") from exc

    row = IssueRow(
        id=raw_id,
        number=number,
        title=title,
        state=state,
        user_login=user_login,
        comments=comments,
        created_at=created_at,
        updated_at=updated_at,
        closed_at=closed_at,
    )
    return raw_id, row


def run_sync(args, stats: RunStats) -> Optional[datetime]:
    """Execute a sync and return the post-run checkpoint."""

    repo = validate_repo(args.repo)
    checkpoint = read_checkpoint(args.db, repo)
    stats.checkpoint = checkpoint

    supplied_since: Optional[datetime] = None
    if args.since is not None:
        supplied_since = parse_since_argument(args.since)

    if checkpoint is not None:
        lower_bound = checkpoint
    else:
        lower_bound = supplied_since

    if lower_bound is not None:
        wire_since = conservative_since(lower_bound)
    else:
        wire_since = None

    owner, repo_name = repo.split("/", 1)
    staged: List[Tuple[IssueRow, bool]] = []
    run_max: Optional[datetime] = None
    seen_next_urls: set[str] = set()

    with GitHubClient(
        base_url=args.base_url,
        token=args.token,
        stats=stats,
        max_requests=args.max_requests,
        max_wait=args.max_wait,
    ) as client:
        url = client.initial_url(owner, repo_name, wire_since)
        while True:
            seen_next_urls.add(url)
            response = client.get_with_retries(url)
            try:
                payload = response.json()
            except Exception as exc:
                raise ResponseError(
                    f"invalid JSON from {describe_url(url)}: {exc}"
                ) from exc
            if not isinstance(payload, list):
                raise ResponseError(
                    f"expected an array from {describe_url(url)}, "
                    f"got {type(payload).__name__}"
                )

            for item in payload:
                converted = issue_from_payload(item)
                if converted is None:
                    continue
                _issue_id, row = converted
                if lower_bound is None or row.updated_at >= lower_bound:
                    staged.append((row, True))
                    if run_max is None or row.updated_at > run_max:
                        run_max = row.updated_at
                else:
                    # Conservative overlap: refresh an already-known issue if
                    # newer, but never insert an item outside the logical
                    # lower bound.
                    staged.append((row, False))

            next_url = next_link(response.headers.get("link"), url)
            if next_url is None:
                break
            if next_url in seen_next_urls:
                raise ResponseError("pagination link cycle detected")
            if next_url.startswith("http://") or next_url.startswith("https://"):
                pass
            else:
                raise ResponseError("pagination next link is not an HTTP URL")
            url = next_url

    if run_max is not None:
        if checkpoint is None:
            new_checkpoint = run_max
        elif run_max > checkpoint:
            new_checkpoint = run_max
        else:
            new_checkpoint = checkpoint
    else:
        new_checkpoint = checkpoint

    apply_success(args.db, repo, staged, new_checkpoint)
    stats.checkpoint = new_checkpoint
    return new_checkpoint