import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from querido.cli.main import app

runner = CliRunner()


@pytest.fixture
def cache_sqlite(tmp_path: Path) -> str:
    db_path = str(tmp_path / "cache_test.db")
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT)")
    conn.execute("INSERT INTO users VALUES (1, 'Alice', 'alice@test.com')")
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER, total REAL)")
    conn.execute("INSERT INTO orders VALUES (1, 1, 99.99)")
    conn.execute("CREATE VIEW user_summary AS SELECT id, name FROM users")
    conn.commit()
    conn.close()
    return db_path


@pytest.fixture
def cache_duckdb(tmp_path: Path) -> str:
    import duckdb

    db_path = str(tmp_path / "cache_test.duckdb")
    conn = duckdb.connect(db_path)
    conn.execute("CREATE TABLE products (id INTEGER, name VARCHAR, price DOUBLE)")
    conn.execute("INSERT INTO products VALUES (1, 'Widget', 9.99)")
    conn.close()
    return db_path


# -- MetadataCache unit tests -------------------------------------------------


def test_cache_sync(tmp_path: Path, cache_sqlite: str):
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector

    cache_path = tmp_path / "test_cache.db"

    with MetadataCache(cache_path) as cache, SQLiteConnector(cache_sqlite) as conn:
        summary = cache.sync("test-conn", conn)

        assert summary["tables"] == 3  # users, orders, user_summary view
        assert summary["columns"] > 0
        assert summary["elapsed"] >= 0


def test_cache_status(tmp_path: Path, cache_sqlite: str):
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector

    cache_path = tmp_path / "test_cache.db"

    with MetadataCache(cache_path) as cache, SQLiteConnector(cache_sqlite) as conn:
        cache.sync("my-db", conn)
        entries = cache.status()

        assert len(entries) == 1
        assert entries[0]["connection"] == "my-db"
        assert entries[0]["tables"] == 3
        assert entries[0]["columns"] > 0
        assert entries[0]["age_hours"] is not None

        # Status for specific connection
        entries = cache.status("my-db")
        assert len(entries) == 1

        # Status for non-existent connection
        entries = cache.status("no-such")
        assert len(entries) == 0


def test_cache_clear(tmp_path: Path, cache_sqlite: str):
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector

    cache_path = tmp_path / "test_cache.db"

    with MetadataCache(cache_path) as cache, SQLiteConnector(cache_sqlite) as conn:
        cache.sync("db1", conn)
        cache.sync("db2", conn)

        # Clear specific connection
        count = cache.clear("db1")
        assert count == 3
        assert len(cache.status("db1")) == 0
        assert len(cache.status("db2")) == 1

        # Clear all
        count = cache.clear()
        assert count == 3
        assert len(cache.status()) == 0


def test_cache_is_fresh(tmp_path: Path, cache_sqlite: str):
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector

    cache_path = tmp_path / "test_cache.db"

    with MetadataCache(cache_path) as cache, SQLiteConnector(cache_sqlite) as conn:
        # Empty cache is not fresh
        assert not cache.is_fresh("test-conn")

        cache.sync("test-conn", conn)

        # Just synced, should be fresh
        assert cache.is_fresh("test-conn")

        # With a tiny TTL, should be stale
        assert not cache.is_fresh("test-conn", ttl_seconds=0)


def test_cache_re_sync_overwrites(tmp_path: Path, cache_sqlite: str):
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector

    cache_path = tmp_path / "test_cache.db"

    with MetadataCache(cache_path) as cache, SQLiteConnector(cache_sqlite) as conn:
        cache.sync("test-conn", conn)
        first = cache.status("test-conn")
        assert first[0]["tables"] == 3

        # Re-sync should overwrite cleanly
        cache.sync("test-conn", conn)
        second = cache.status("test-conn")
        assert second[0]["tables"] == 3


def test_sync_tables_only(tmp_path: Path, cache_sqlite: str):
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector

    cache_path = tmp_path / "test_cache.db"

    with MetadataCache(cache_path) as cache, SQLiteConnector(cache_sqlite) as conn:
        count = cache.sync_tables_only("test-conn", conn)
        assert count == 3  # users, orders, user_summary

        # Cache should be fresh
        assert cache.is_fresh("test-conn")

        # Table lookup should work
        assert cache.has_table("test-conn", "users") is True
        assert cache.has_table("test-conn", "nonexistent") is False

        # Columns should NOT be cached (tables-only sync)
        assert cache.get_cached_columns("test-conn", "users") is None


def test_background_cache_warm_owns_resources_and_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cache worker must use thread-local handles and commit table rows."""
    from threading import Thread
    from typing import cast

    from querido.cache import MetadataCache
    from querido.cli._pipeline import _maybe_warm_cache
    from querido.connectors.base import Connector

    class ConcurrentConnector:
        supports_concurrent_queries = True

    class WorkerConnector:
        def __enter__(self):
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def get_tables(self) -> list[dict]:
            return [{"name": "events", "type": "table"}]

    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    monkeypatch.setattr("querido.config.load_connections", lambda: {"warehouse": {}})
    monkeypatch.setattr(
        "querido.connectors.factory.create_connector", lambda config: WorkerConnector()
    )

    outer = cast(Connector, ConcurrentConnector())
    thread = _maybe_warm_cache("warehouse", {"type": "snowflake"}, outer)
    assert isinstance(thread, Thread)
    thread.join(timeout=2)
    assert not thread.is_alive()

    with MetadataCache() as cache:
        assert cache.has_table("warehouse", "events") is True


def test_has_table_and_get_cached(tmp_path: Path, cache_sqlite: str):
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector

    cache_path = tmp_path / "test_cache.db"

    with MetadataCache(cache_path) as cache, SQLiteConnector(cache_sqlite) as conn:
        # Empty cache returns None (not False)
        assert cache.has_table("test-conn", "users") is None

        cache.sync("test-conn", conn)

        # Full sync populates both tables and columns
        assert cache.has_table("test-conn", "users") is True
        assert cache.has_table("test-conn", "orders") is True
        assert cache.has_table("test-conn", "nope") is False

        cols = cache.get_cached_columns("test-conn", "users")
        assert cols is not None
        col_names = [c["name"] for c in cols]
        assert "id" in col_names
        assert "name" in col_names

        tables = cache.get_cached_tables("test-conn")
        assert tables is not None
        assert len(tables) == 3


def test_cached_catalog_preserves_canonical_column_names_and_types(
    tmp_path: Path, cache_sqlite: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector
    from querido.core.catalog import get_catalog_cached

    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    with MetadataCache() as cache, SQLiteConnector(cache_sqlite) as conn:
        cache.sync("warehouse", conn)

    catalog = get_catalog_cached("warehouse")

    assert catalog is not None
    users = next(table for table in catalog["tables"] if table["name"] == "users")
    columns = {column["name"]: column["type"] for column in users["columns"]}
    assert columns["id"] == "INTEGER"
    assert columns["email"] == "TEXT"


def test_tables_only_refresh_invalidates_full_snapshot_but_keeps_tables_usable(
    tmp_path: Path, cache_sqlite: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector
    from querido.core.catalog import get_catalog_cached

    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    with MetadataCache() as cache, SQLiteConnector(cache_sqlite) as conn:
        cache.sync("warehouse", conn)
        cache.sync_tables_only("warehouse", conn)

    assert get_catalog_cached("warehouse") is None
    tables_catalog = get_catalog_cached("warehouse", tables_only=True)
    assert tables_catalog is not None
    assert {table["name"] for table in tables_catalog["tables"]} == {
        "orders",
        "user_summary",
        "users",
    }


def test_partial_full_sync_is_not_a_complete_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from querido.cache import MetadataCache
    from querido.core.catalog import get_catalog_cached

    class PartialConnector:
        supports_concurrent_queries = False

        def get_tables(self) -> list[dict]:
            return [
                {"name": "good", "type": "table"},
                {"name": "broken", "type": "table"},
            ]

        def get_columns(self, table: str) -> list[dict]:
            if table == "broken":
                raise RuntimeError("metadata unavailable")
            return [{"name": "id", "type": "NUMBER", "nullable": False}]

    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    with MetadataCache() as cache:
        summary = cache.sync("warehouse", PartialConnector())  # type: ignore[arg-type]

    assert summary["columns"] == 1
    assert get_catalog_cached("warehouse") is None
    assert get_catalog_cached("warehouse", tables_only=True) is not None


def test_catalog_snapshot_preserves_successful_zero_column_table(tmp_path: Path) -> None:
    from querido.cache import MetadataCache

    class ZeroColumnConnector:
        supports_concurrent_queries = False

        def get_tables(self) -> list[dict]:
            return [{"name": "external_object", "type": "table"}]

        def get_columns(self, table: str) -> list[dict]:
            return []

    with MetadataCache(tmp_path / "cache.db") as cache:
        cache.sync("warehouse", ZeroColumnConnector())  # type: ignore[arg-type]
        catalog = cache.get_catalog_snapshot("warehouse")

    assert catalog is not None
    assert catalog["tables"][0]["columns"] == []


def test_catalog_snapshot_uses_explicit_read_transaction(
    tmp_path: Path, cache_sqlite: str
) -> None:
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector

    with MetadataCache(tmp_path / "cache.db") as cache, SQLiteConnector(cache_sqlite) as conn:
        cache.sync("warehouse", conn)
        statements: list[str] = []
        cache._conn.set_trace_callback(statements.append)
        catalog = cache.get_catalog_snapshot("warehouse")

    assert catalog is not None
    assert statements[0] == "begin"
    assert statements[-1] == "COMMIT"


def test_cli_full_sync_retries_tables_only_warm(
    cache_sqlite: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from querido.cache import MetadataCache
    from querido.connectors.sqlite import SQLiteConnector

    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    with MetadataCache() as cache, SQLiteConnector(cache_sqlite) as conn:
        cache.sync_tables_only(cache_sqlite, conn)

    result = runner.invoke(app, ["cache", "sync", "-c", cache_sqlite])
    assert result.exit_code == 0, result.output
    assert "Cached" in result.output
    with MetadataCache() as cache:
        assert cache.are_columns_fresh(cache_sqlite)


def test_cli_full_sync_retries_partial_snapshot(
    cache_sqlite: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from querido.cache import MetadataCache

    class PartialConnector:
        supports_concurrent_queries = False

        def get_tables(self) -> list[dict]:
            return [{"name": "broken", "type": "table"}]

        def get_columns(self, table: str) -> list[dict]:
            raise RuntimeError("metadata unavailable")

    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    with MetadataCache() as cache:
        cache.sync(cache_sqlite, PartialConnector())  # type: ignore[arg-type]
        assert not cache.are_columns_fresh(cache_sqlite)

    result = runner.invoke(app, ["cache", "sync", "-c", cache_sqlite])
    assert result.exit_code == 0, result.output
    assert "Cached" in result.output
    with MetadataCache() as cache:
        assert cache.are_columns_fresh(cache_sqlite)


# -- CLI command tests --------------------------------------------------------


def test_cli_cache_sync(cache_sqlite: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    result = runner.invoke(app, ["cache", "sync", "-c", cache_sqlite])
    assert result.exit_code == 0
    assert "Cached" in result.output or "cached" in result.output.lower()


def test_cli_cache_status_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    result = runner.invoke(app, ["cache", "status"])
    assert result.exit_code == 0


def test_cli_cache_status_after_sync(
    cache_sqlite: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    runner.invoke(app, ["cache", "sync", "-c", cache_sqlite])
    result = runner.invoke(app, ["cache", "status"])
    assert result.exit_code == 0
    assert cache_sqlite in result.output or "tables" in result.output.lower()


def test_cli_cache_status_json(cache_sqlite: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    runner.invoke(app, ["cache", "sync", "-c", cache_sqlite])
    result = runner.invoke(app, ["--format", "json", "cache", "status"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["command"] == "cache status"
    assert "entries" in payload["data"]


def test_cli_cache_status_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    result = runner.invoke(app, ["-f", "yaml", "cache", "status"])
    assert result.exit_code == 0, result.output
    assert "entries:" in result.output


def test_cli_cache_clear(cache_sqlite: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    runner.invoke(app, ["cache", "sync", "-c", cache_sqlite])
    result = runner.invoke(app, ["cache", "clear"])
    assert result.exit_code == 0
    assert "Cleared" in result.output or "cleared" in result.output.lower()


def test_cli_cache_clear_specific(
    cache_sqlite: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    runner.invoke(app, ["cache", "sync", "-c", cache_sqlite])
    result = runner.invoke(app, ["cache", "clear", "-c", cache_sqlite])
    assert result.exit_code == 0
    assert "Cleared" in result.output


# -- Search with cache integration -------------------------------------------


def test_catalog_pattern_uses_cache(
    cache_sqlite: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    # First sync the cache
    runner.invoke(app, ["cache", "sync", "-c", cache_sqlite])
    # catalog --pattern falls back gracefully (cache and live both work)
    result = runner.invoke(
        app,
        ["--format", "json", "catalog", "-p", "user", "-c", cache_sqlite],
    )
    assert result.exit_code == 0
    data = json.loads(result.output)["data"]
    assert data["table_count"] > 0


def test_catalog_pattern_live(cache_sqlite: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    result = runner.invoke(
        app,
        ["--format", "json", "catalog", "-p", "user", "-c", cache_sqlite, "--live"],
    )
    assert result.exit_code == 0
    data = json.loads(result.output)["data"]
    assert data["table_count"] > 0


# -- DuckDB cache tests -------------------------------------------------------


def test_cache_sync_duckdb(cache_duckdb: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("QDO_CONFIG", str(tmp_path))
    result = runner.invoke(app, ["cache", "sync", "-c", cache_duckdb])
    assert result.exit_code == 0
    assert "Cached" in result.output
