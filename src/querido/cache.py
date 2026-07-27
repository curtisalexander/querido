"""Local metadata cache for fast table / column lookups.

Stores table and column metadata in a local SQLite database so that
fuzzy suggestions and tab completion are instant — especially for
large Snowflake databases.
"""

from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from querido.connectors.base import Connector

# Default time-to-live for cached metadata (seconds)
DEFAULT_TTL_SECONDS = 24 * 60 * 60  # 24 hours

#: Cache DB schema version, stored in SQLite's ``pragma user_version``.
#: Bump when the table shapes below change; a mismatched cache is dropped
#: and rebuilt — it's a cache, so the cost is one re-sync, never data loss.
CACHE_SCHEMA_VERSION = 2

_SCHEMA_SQL = """\
create table if not exists cached_tables (
    connection text not null,
    table_name text not null,
    table_type text not null,
    cached_at real not null,
    primary key (connection, table_name)
);

create table if not exists cached_columns (
    connection text not null,
    table_name text not null,
    column_name text not null,
    column_type text not null,
    nullable integer not null,
    comment text,
    cached_at real not null,
    primary key (connection, table_name, column_name)
);

create table if not exists cache_state (
    connection text primary key,
    tables_cached_at real not null,
    columns_cached_at real,
    columns_complete integer not null
);
"""


class MetadataCache:
    """SQLite-backed metadata cache."""

    def __init__(self, cache_path: Path | None = None) -> None:
        if cache_path is None:
            from querido.config import get_config_dir

            cache_dir = get_config_dir()
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_path = cache_dir / "cache.db"

        self._path = cache_path
        self._conn = sqlite3.connect(str(cache_path))
        self._conn.row_factory = sqlite3.Row
        found_version = self._conn.execute("pragma user_version").fetchone()[0]
        if found_version != CACHE_SCHEMA_VERSION:
            # Stale or pre-versioning cache — drop and rebuild.
            self._conn.executescript(
                "drop table if exists cached_tables;\n"
                "drop table if exists cached_columns;\n"
                "drop table if exists cache_state;"
            )
            self._conn.execute(f"pragma user_version = {CACHE_SCHEMA_VERSION}")
        self._conn.executescript(_SCHEMA_SQL)

    def sync(
        self,
        connection_name: str,
        connector: Connector,
    ) -> dict:
        """Fetch all table/column metadata and store it in the cache.

        Returns a summary dict with keys: tables, columns, elapsed.
        """
        start = time.monotonic()
        now = time.time()

        # Clear old data for this connection
        self._conn.execute("delete from cached_tables where connection = ?", (connection_name,))
        self._conn.execute("delete from cached_columns where connection = ?", (connection_name,))

        tables = connector.get_tables()
        table_count = 0
        column_count = 0

        for tbl in tables:
            self._conn.execute(
                "insert into cached_tables (connection, table_name, table_type, cached_at) "
                "values (?, ?, ?, ?)",
                (connection_name, tbl["name"], tbl["type"], now),
            )
            table_count += 1

        # Fetch column metadata — use parallel fetching for concurrent connectors
        concurrent = getattr(connector, "supports_concurrent_queries", False)
        table_names = [t["name"] for t in tables]

        def _fetch_cols(tbl_name: str) -> tuple[str, list[dict], bool]:
            try:
                return tbl_name, connector.get_columns(tbl_name), True
            except Exception as exc:
                print(
                    f"Warning: could not read columns for '{tbl_name}': {exc}",
                    file=sys.stderr,
                )
                return tbl_name, [], False

        columns_complete = True

        if concurrent and len(table_names) > 1:
            from concurrent.futures import ThreadPoolExecutor, as_completed

            max_workers = min(len(table_names), 4)
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {pool.submit(_fetch_cols, n): n for n in table_names}
                for future in as_completed(futures):
                    tbl_name, columns, succeeded = future.result()
                    columns_complete = columns_complete and succeeded
                    column_count += self._insert_columns(connection_name, tbl_name, columns, now)
        else:
            for tbl_name in table_names:
                _, columns, succeeded = _fetch_cols(tbl_name)
                columns_complete = columns_complete and succeeded
                column_count += self._insert_columns(connection_name, tbl_name, columns, now)

        self._conn.execute(
            "insert or replace into cache_state "
            "(connection, tables_cached_at, columns_cached_at, columns_complete) "
            "values (?, ?, ?, ?)",
            (connection_name, now, now, 1 if columns_complete else 0),
        )

        self._conn.commit()
        elapsed = time.monotonic() - start

        return {"tables": table_count, "columns": column_count, "elapsed": round(elapsed, 2)}

    def sync_tables_only(
        self,
        connection_name: str,
        connector: Connector,
    ) -> int:
        """Fetch table names and cache them (no column metadata).

        This is a lightweight alternative to :meth:`sync` designed for
        auto-warming the cache in the background.  Only the table list is
        fetched — column metadata is skipped because fetching columns for
        every table is the expensive part of a full sync.

        Returns the number of tables cached.
        """
        now = time.time()

        self._conn.execute("delete from cached_tables where connection = ?", (connection_name,))

        tables = connector.get_tables()
        for tbl in tables:
            self._conn.execute(
                "insert into cached_tables (connection, table_name, table_type, cached_at) "
                "values (?, ?, ?, ?)",
                (connection_name, tbl["name"], tbl["type"], now),
            )

        state = self._conn.execute(
            "select columns_cached_at from cache_state where connection = ?",
            (connection_name,),
        ).fetchone()
        self._conn.execute(
            "insert or replace into cache_state "
            "(connection, tables_cached_at, columns_cached_at, columns_complete) "
            "values (?, ?, ?, 0)",
            (connection_name, now, state["columns_cached_at"] if state else None),
        )

        self._conn.commit()
        return len(tables)

    def _insert_columns(
        self, connection_name: str, tbl_name: str, columns: list[dict], now: float
    ) -> int:
        """Insert column rows into the cache and return the count."""
        count = 0
        for col in columns:
            self._conn.execute(
                "insert into cached_columns "
                "(connection, table_name, column_name, column_type, "
                "nullable, comment, cached_at) "
                "values (?, ?, ?, ?, ?, ?, ?)",
                (
                    connection_name,
                    tbl_name,
                    col["name"],
                    col["type"],
                    1 if col.get("nullable") else 0,
                    col.get("comment"),
                    now,
                ),
            )
            count += 1
        return count

    def status(self, connection_name: str | None = None) -> list[dict]:
        """Return cache status for one or all connections.

        Returns list of dicts with keys: connection, tables, columns, cached_at, age_hours.
        """
        now = time.time()

        if connection_name:
            where = "where connection = ?"
            params: tuple = (connection_name,)
        else:
            where = ""
            params = ()

        rows = self._conn.execute(
            f"select connection, count(*) as table_count, max(cached_at) as last_cached "
            f"from cached_tables {where} group by connection order by connection",
            params,
        ).fetchall()

        results = []
        for row in rows:
            conn_name = row["connection"]
            col_count = self._conn.execute(
                "select count(*) as cnt from cached_columns where connection = ?",
                (conn_name,),
            ).fetchone()["cnt"]

            last_cached = row["last_cached"]
            age_hours = round((now - last_cached) / 3600, 1) if last_cached else None

            results.append(
                {
                    "connection": conn_name,
                    "tables": row["table_count"],
                    "columns": col_count,
                    "cached_at": last_cached,
                    "age_hours": age_hours,
                }
            )

        return results

    def clear(self, connection_name: str | None = None) -> int:
        """Clear cached metadata. Returns number of tables removed."""
        if connection_name:
            cursor = self._conn.execute(
                "select count(*) as cnt from cached_tables where connection = ?",
                (connection_name,),
            )
            count = cursor.fetchone()["cnt"]
            self._conn.execute(
                "delete from cached_tables where connection = ?", (connection_name,)
            )
            self._conn.execute(
                "delete from cached_columns where connection = ?", (connection_name,)
            )
            self._conn.execute("delete from cache_state where connection = ?", (connection_name,))
        else:
            cursor = self._conn.execute("select count(*) as cnt from cached_tables")
            count = cursor.fetchone()["cnt"]
            self._conn.execute("delete from cached_tables")
            self._conn.execute("delete from cached_columns")
            self._conn.execute("delete from cache_state")

        self._conn.commit()
        return count

    def has_table(self, connection_name: str, table: str) -> bool | None:
        """Check if a table exists in the cache.

        Returns ``True``/``False`` if the cache is fresh, or ``None`` if the
        cache is stale or empty (caller should fall back to a live query).
        """
        if not self.is_fresh(connection_name):
            return None
        row = self._conn.execute(
            "select 1 from cached_tables where connection = ? and lower(table_name) = lower(?)",
            (connection_name, table),
        ).fetchone()
        return row is not None

    def get_cached_columns(self, connection_name: str, table: str) -> list[dict] | None:
        """Return cached column metadata for a table, or None if stale/missing."""
        if not self.are_columns_fresh(connection_name):
            return None
        rows = self._conn.execute(
            "select column_name, column_type, nullable, comment "
            "from cached_columns "
            "where connection = ? and lower(table_name) = lower(?)",
            (connection_name, table),
        ).fetchall()
        return [
            {
                "name": r["column_name"],
                "type": r["column_type"],
                "nullable": bool(r["nullable"]),
                "default": None,
                "primary_key": False,
                "comment": r["comment"],
            }
            for r in rows
        ]

    def get_cached_tables(self, connection_name: str) -> list[dict] | None:
        """Return cached table list, or None if stale/missing."""
        if not self.is_fresh(connection_name):
            return None
        rows = self._conn.execute(
            "select table_name, table_type from cached_tables "
            "where connection = ? order by table_name",
            (connection_name,),
        ).fetchall()
        if not rows:
            return None
        return [{"name": r["table_name"], "type": r["table_type"]} for r in rows]

    def get_catalog_snapshot(
        self,
        connection_name: str,
        *,
        tables_only: bool = False,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict | None:
        """Return one fresh catalog generation from an explicit read transaction."""
        self._conn.execute("begin")
        try:
            state = self._conn.execute(
                "select tables_cached_at, columns_cached_at, columns_complete "
                "from cache_state where connection = ?",
                (connection_name,),
            ).fetchone()
            if state is None or (time.time() - state["tables_cached_at"]) >= ttl_seconds:
                return None
            if not tables_only and (
                not state["columns_complete"]
                or state["columns_cached_at"] is None
                or (time.time() - state["columns_cached_at"]) >= ttl_seconds
            ):
                return None

            table_rows = self._conn.execute(
                "select table_name, table_type from cached_tables "
                "where connection = ? order by table_name",
                (connection_name,),
            ).fetchall()
            columns_by_table: dict[str, list[dict]] = {}
            if not tables_only:
                column_rows = self._conn.execute(
                    "select table_name, column_name, column_type, nullable, comment "
                    "from cached_columns where connection = ? "
                    "order by table_name, rowid",
                    (connection_name,),
                ).fetchall()
                for row in column_rows:
                    columns_by_table.setdefault(row["table_name"], []).append(
                        {
                            "name": row["column_name"],
                            "type": row["column_type"],
                            "nullable": bool(row["nullable"]),
                            "comment": row["comment"] or "",
                        }
                    )

            tables = [
                {
                    "name": row["table_name"],
                    "type": row["table_type"],
                    "row_count": None,
                    "columns": None
                    if tables_only
                    else columns_by_table.get(row["table_name"], []),
                }
                for row in table_rows
            ]
            return {"tables": tables, "table_count": len(tables)}
        finally:
            self._conn.commit()

    def is_fresh(self, connection_name: str, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> bool:
        """Check if the cached table list is fresh (within TTL)."""
        row = self._conn.execute(
            "select tables_cached_at as last from cache_state where connection = ?",
            (connection_name,),
        ).fetchone()

        if row is None or row["last"] is None:
            return False

        return (time.time() - row["last"]) < ttl_seconds

    def are_columns_fresh(
        self, connection_name: str, ttl_seconds: int = DEFAULT_TTL_SECONDS
    ) -> bool:
        """Check for a fresh, complete full-column snapshot."""
        row = self._conn.execute(
            "select columns_cached_at, columns_complete from cache_state where connection = ?",
            (connection_name,),
        ).fetchone()
        if row is None or not row["columns_complete"] or row["columns_cached_at"] is None:
            return False
        return (time.time() - row["columns_cached_at"]) < ttl_seconds

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> MetadataCache:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
