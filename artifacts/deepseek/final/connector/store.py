"""DuckDB persistence for issues and the sync checkpoint."""

import os
from datetime import datetime, timezone

import duckdb

from .errors import StoreError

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

UPSERT_ISSUE = """
INSERT INTO issues (id, number, title, state, user_login, comments,
                    created_at, updated_at, closed_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (id) DO UPDATE SET
    number = excluded.number,
    title = excluded.title,
    state = excluded.state,
    user_login = excluded.user_login,
    comments = excluded.comments,
    created_at = excluded.created_at,
    updated_at = excluded.updated_at,
    closed_at = excluded.closed_at
"""

UPSERT_STATE = """
INSERT INTO sync_state (repo, last_updated_at)
VALUES (?, ?)
ON CONFLICT (repo) DO UPDATE SET last_updated_at = excluded.last_updated_at
"""

_CHUNK = 500


def _coerce_timestamp(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise StoreError(f"cannot read timestamp value {value!r}") from exc
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    raise StoreError(f"unexpected timestamp value type: {type(value).__name__}")


def read_checkpoint(db_path, repo):
    """Return the stored checkpoint for ``repo`` or None; never writes."""
    if not os.path.exists(db_path):
        return None
    if os.path.isdir(db_path):
        raise StoreError(f"database path is a directory: {db_path}")
    try:
        if os.path.getsize(db_path) == 0:
            return None
    except OSError as exc:
        raise StoreError(f"cannot inspect database file: {exc}") from exc
    try:
        con = duckdb.connect(database=db_path, read_only=True)
    except Exception as exc:
        raise StoreError(f"cannot open database read-only: {exc}") from exc
    row = None
    try:
        try:
            row = con.execute(
                "SELECT last_updated_at FROM sync_state WHERE repo = ?", [repo]
            ).fetchone()
        except duckdb.Error as exc:
            message = str(exc).lower()
            if "does not exist" in message or "catalog" in message:
                return None
            raise StoreError(f"cannot read sync_state: {exc}") from exc
    finally:
        try:
            con.close()
        except Exception:
            pass
    if row is None or row[0] is None:
        return None
    return _coerce_timestamp(row[0])


def _apply_issues(con, rows):
    if not rows:
        return
    ids = [row.id for row in rows]
    existing = {}
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start:start + _CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        result = con.execute(
            f"SELECT id, updated_at FROM issues WHERE id IN ({placeholders})", chunk
        ).fetchall()
        for rid, updated in result:
            existing[rid] = _coerce_timestamp(updated)

    params = []
    for row in rows:
        current = existing.get(row.id)
        if current is not None and current > row.updated_at:
            continue
        params.append(
            (
                row.id,
                row.number,
                row.title,
                row.state,
                row.user_login,
                row.comments,
                row.created_at,
                row.updated_at,
                row.closed_at,
            )
        )
    if params:
        con.executemany(UPSERT_ISSUE, params)


def _apply_checkpoint(con, repo, max_received):
    row = con.execute(
        "SELECT last_updated_at FROM sync_state WHERE repo = ?", [repo]
    ).fetchone()
    current = _coerce_timestamp(row[0]) if row is not None else None
    if max_received is None:
        return current
    if current is not None and current >= max_received:
        return current
    con.execute(UPSERT_STATE, [repo, max_received])
    return max_received


def write_all(db_path, repo, rows, max_received):
    """Atomically upsert issue rows and the checkpoint.

    Returns the checkpoint value now stored (or None). On any failure the
    transaction is rolled back and, if this call created the database file,
    the new file is removed again.
    """
    existed = os.path.exists(db_path)
    if existed and os.path.isdir(db_path):
        raise StoreError(f"database path is a directory: {db_path}")
    try:
        con = duckdb.connect(database=db_path)
    except Exception as exc:
        raise StoreError(f"cannot open database for writing: {exc}") from exc
    committed = False
    try:
        try:
            con.execute("BEGIN TRANSACTION")
            con.execute(CREATE_ISSUES)
            con.execute(CREATE_SYNC_STATE)
            _apply_issues(con, list(rows))
            final_checkpoint = _apply_checkpoint(con, repo, max_received)
            con.execute("COMMIT")
            committed = True
            return final_checkpoint
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
    except StoreError:
        raise
    except Exception as exc:
        raise StoreError(f"database write failed: {exc}") from exc
    finally:
        try:
            con.close()
        except Exception:
            pass
        if not committed and not existed:
            for path in (db_path, db_path + ".wal"):
                try:
                    if os.path.exists(path):
                        os.remove(path)
                except OSError:
                    pass
