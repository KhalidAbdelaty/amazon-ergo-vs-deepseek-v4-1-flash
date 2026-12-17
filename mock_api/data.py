"""Build GitHub-shaped issue and pull request objects for the mock API.

Objects follow the `Issue` schema in docs/01_list_repository_issues.md for API
version 2026-03-10: no singular `assignee` field, and pull requests carry a
`pull_request` object.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

BASE_TIME = datetime(2026, 10, 1, 9, 0, 0, tzinfo=timezone.utc)
OWNER, REPO = "octo-org", "widgets"


def ts(minutes: int) -> str:
    """Timestamp `minutes` after BASE_TIME, in GitHub's ISO 8601 format."""
    return (BASE_TIME + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _user(login):
    if login is None:
        return None
    return {"login": login, "id": sum(ord(c) * 31 ** n for n, c in enumerate(login)) % 10_000_000, "node_id": f"U_{login}",
            "avatar_url": f"https://avatars.example/{login}", "gravatar_id": "",
            "url": f"https://api.github.com/users/{login}", "type": "User", "site_admin": False}


def make_item(number, *, created, updated, state="open", closed=None, title=None,
              login="octocat", comments=0, pr=False, id_offset=9_000_000):
    """One issue (or pull request when pr=True). Times are minutes after BASE_TIME."""
    base = f"https://api.github.com/repos/{OWNER}/{REPO}"
    item = {
        "id": id_offset + number,
        "node_id": f"I_kw{number}",
        "url": f"{base}/issues/{number}",
        "repository_url": base,
        "labels_url": f"{base}/issues/{number}/labels{{/name}}",
        "comments_url": f"{base}/issues/{number}/comments",
        "events_url": f"{base}/issues/{number}/events",
        "html_url": f"https://github.com/{OWNER}/{REPO}/issues/{number}",
        "number": number,
        "state": state,
        "state_reason": "completed" if state == "closed" else None,
        "title": title if title is not None else f"Issue {number}",
        "body": f"Body of item {number}",
        "user": _user(login),
        "labels": [],
        "assignees": [],
        "milestone": None,
        "locked": False,
        "comments": comments,
        "created_at": ts(created),
        "updated_at": ts(updated),
        "closed_at": ts(closed) if closed is not None else None,
        "author_association": "CONTRIBUTOR",
    }
    if pr:
        item["html_url"] = f"https://github.com/{OWNER}/{REPO}/pull/{number}"
        item["pull_request"] = {
            "url": f"{base}/pulls/{number}",
            "html_url": f"https://github.com/{OWNER}/{REPO}/pull/{number}",
            "diff_url": f"https://github.com/{OWNER}/{REPO}/pull/{number}.diff",
            "patch_url": f"https://github.com/{OWNER}/{REPO}/pull/{number}.patch",
            "merged_at": None,
        }
    return item


def dataset(n_items, *, pr_every=4, closed_every=3, start=0, step=7, first_number=1):
    """A deterministic mix of open issues, closed issues, and pull requests.

    Item k is created at start + k*step minutes and updated a little later, so
    created and updated orders differ slightly but never tie.
    """
    items = []
    for k in range(n_items):
        number = first_number + k
        created = start + k * step
        updated = created + 3 + (k * 5) % 11
        is_pr = pr_every and number % pr_every == 0
        closed = (not is_pr) and closed_every and number % closed_every == 0
        items.append(make_item(
            number, created=created, updated=updated,
            state="closed" if closed else "open",
            closed=updated if closed else None,
            comments=k % 6, pr=bool(is_pr), login=f"user{k % 9}",
        ))
    return items


def issues_only(items):
    return [i for i in items if "pull_request" not in i]


def expected_rows(items):
    """Rows the `issues` table must hold for these items, computed independently."""
    rows = []
    for i in issues_only(items):
        rows.append((
            i["id"], i["number"], i["title"], i["state"],
            i["user"]["login"] if i["user"] else None, i["comments"],
            i["created_at"], i["updated_at"], i["closed_at"],
        ))
    return sorted(rows)
