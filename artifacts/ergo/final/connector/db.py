"""DuckDB persistence for the connector."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, Optional, Set

import duckdb

from .util import ConnectorError


@dataclass(frozen=True)
class IssueRow:
    id: int
    number: int
    title: str
    state: str
    user_login: Optional[str]
    comments: int
    created_at: datetime
    updated_at: datetime
    closed_at: Optional[datetime]


CREATE_ISSUES = """
CREATE TABLE IF NOT EXISTS issues (
    id BIGINT PRIMARY KEY,
    number INTEGER,
    title VARCHAR,
    state VARCHAR,
    user_login VARCHAR,
    comments INTEGER,
    created_at TIMESTAMP,
    updated_at TIMESTAMP,
    closed_at TIMESTAMP
)
"""

CREATE_SYNC_STATE = """
CREATE TABLE IF NOT EXISTS sync_state (
    repo VARCHAR PRIMARY KEY,
    last_updated_at TIMESTAMP
)
"""


def read_checkpoint(db_path: str, repo: str) -> Optional[datetime]:
    """Read a checkpoint without creating or mutating the database."""

    if not os.path.exists(db_path) or os.path.getsize(db_path) == 0:
        return None
    try:
        connection = duckdb.connect(db_path, read_only=True)
        try:
            exists = connection.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = 'main' AND table_name = 'sync_state'"
            ).fetchone()
            if not exists:
                return None
            row = connection.execute(
                "SELECT last_updated_at FROM sync_state WHERE repo = ?", [repo]
            ).fetchone()
            if row is None:
                return None
            value = row[0]
            if isinstance(value, datetime):
                return value
            if value is None:
                return None
            from .util import parse_datetime

            return parse_datetime(str(value), field="last_updated_at")
        finally:
            connection.close()
    except (duckdb.Error, OSError) as exc:
        raise ConnectorError(f"cannot read checkpoint: {exc}") from exc


def _merge_issue(
    connection: duckdb.DuckDBPyConnection,
    issue: IssueRow,
    *,
    insert_allowed: bool,
) -> None:
    if insert_allowed:
        connection.execute(
            """
            INSERT INTO issues (
                id, number, title, state, user_login, comments,
                created_at, updated_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                number = EXCLUDED.number,
                title = EXCLUDED.title,
                state = EXCLUDED.state,
                user_login = EXCLUDED.user_login,
                comments = EXCLUDED.comments,
                created_at = EXCLUDED.created_at,
                updated_at = EXCLUDED.updated_at,
                closed_at = EXCLUDED.closed_at
            WHERE EXCLUDED.updated_at >= issues.updated_at
            """,
            [
                issue.id,
                issue.number,
                issue.title,
                issue.state,
                issue.user_login,
                issue.comments,
                issue.created_at,
                issue.updated_at,
                issue.closed_at,
            ],
        )
    else:
        connection.execute(
            """
            UPDATE issues SET
                number = ?, title = ?, state = ?, user_login = ?,
                comments = ?, created_at = ?, updated_at = ?, closed_at = ?
            WHERE id = ? AND ? >= updated_at
            """,
            [
                issue.number,
                issue.title,
                issue.state,
                issue.user_login,
                issue.comments,
                issue.created_at,
                issue.updated_at,
                issue.closed_at,
                issue.id,
                issue.updated_at,
            ],
        )


def apply_success(
    db_path: str,
    repo: str,
    staged: Iterable[tuple[IssueRow, bool]],
    new_checkpoint: Optional[datetime],
) -> None:
    """Atomically merge staged issues and advance the checkpoint.

    Each staged entry is ``(row, insert_allowed)``.  ``insert_allowed`` is false
    for overlap rows outside the logical lower bound; those rows may refresh an
    existing issue but can never insert a new one.
    """

    try:
        connection = duckdb.connect(db_path)
        try:
            connection.execute("BEGIN TRANSACTION")
            connection.execute(CREATE_ISSUES)
            connection.execute(CREATE_SYNC_STATE)
            for issue, insert_allowed in staged:
                _merge_issue(connection, issue, insert_allowed=insert_allowed)
            if new_checkpoint is not None:
                connection.execute(
                    """
                    INSERT INTO sync_state (repo, last_updated_at)
                    VALUES (?, ?)
                    ON CONFLICT (repo) DO UPDATE SET
                        last_updated_at = EXCLUDED.last_updated_at
                    WHERE EXCLUDED.last_updated_at > sync_state.last_updated_at
                       OR sync_state.last_updated_at IS NULL
                    """,
                    [repo, new_checkpoint],
                )
            connection.execute("COMMIT")
        except BaseException:
            try:
                connection.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            connection.close()
    except ConnectorError:
        raise
    except (duckdb.Error, OSError) as exc:
        raise ConnectorError(f"cannot write database: {exc}") from exc