"""Parsing, validation, and normalization of issue records."""

from dataclasses import dataclass
from datetime import datetime, timezone

from .errors import ProtocolError


@dataclass(frozen=True)
class IssueRow:
    id: int
    number: int
    title: str
    state: str
    user_login: str | None
    comments: int
    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None


def parse_timestamp(value, field):
    """Parse an API timestamp into a naive UTC datetime."""
    if not isinstance(value, str):
        raise ProtocolError(f"field {field!r} must be an ISO-8601 string, got {value!r}")
    text = value.strip()
    if not text:
        raise ProtocolError(f"field {field!r} is an empty timestamp")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ProtocolError(f"field {field!r} is not a valid timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def _require_int(item, key):
    value = item.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(f"issue field {key!r} must be an integer, got {value!r}")
    return value


def _require_str(item, key):
    value = item.get(key)
    if not isinstance(value, str):
        raise ProtocolError(f"issue field {key!r} must be a string, got {value!r}")
    return value


def is_pull_request(item):
    """The docs identify pull requests by the presence of the pull_request key."""
    value = item.get("pull_request")
    return value is not None


def parse_issue(item):
    if not isinstance(item, dict):
        raise ProtocolError(f"issue item must be an object, got {type(item).__name__}")

    issue_id = _require_int(item, "id")
    number = _require_int(item, "number")
    title = _require_str(item, "title")
    state = _require_str(item, "state")
    comments = _require_int(item, "comments")
    created_at = parse_timestamp(item.get("created_at"), "created_at")
    updated_at = parse_timestamp(item.get("updated_at"), "updated_at")

    user = item.get("user")
    if user is None:
        user_login = None
    elif isinstance(user, dict):
        login = user.get("login")
        if not isinstance(login, str):
            raise ProtocolError(f"issue field 'user.login' must be a string, got {login!r}")
        user_login = login
    else:
        raise ProtocolError(f"issue field 'user' must be an object or null, got {user!r}")

    closed_raw = item.get("closed_at")
    if closed_raw is None:
        closed_at = None
    else:
        closed_at = parse_timestamp(closed_raw, "closed_at")

    return IssueRow(
        id=issue_id,
        number=number,
        title=title,
        state=state,
        user_login=user_login,
        comments=comments,
        created_at=created_at,
        updated_at=updated_at,
        closed_at=closed_at,
    )
