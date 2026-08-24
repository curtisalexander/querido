from __future__ import annotations

import threading
from contextlib import suppress
from typing import Self


class SnowflakeConnector:
    """Snowflake connector.

    ``_columns_cache`` key convention: fully-qualified uppercase
    ``f"{DATABASE}.{SCHEMA}.{TABLE}"``. Snowflake stores unquoted
    identifiers as uppercase, and the connector supports session-level
    ``database``/``schema`` defaults plus qualified names — keying by
    the fully-resolved triple prevents two different tables with the
    same leaf name from colliding across schemas.
    """

    dialect = "snowflake"
    parameter_placeholder = "%s"
    supports_concurrent_queries = True

    def __init__(self, **kwargs: object) -> None:
        import snowflake.connector  # type: ignore[import-not-found]

        # Pop qdo-specific keys that aren't Snowflake connect params
        kwargs.pop("type", None)

        # Map qdo 'auth' shorthand to Snowflake 'authenticator'
        if "auth" in kwargs:
            kwargs["authenticator"] = kwargs.pop("auth")

        # Support Snowflake's native connections.toml via connection_name
        if "snowflake_connection" in kwargs:
            kwargs["connection_name"] = kwargs.pop("snowflake_connection")

        # Load private key from file when private_key_path is provided.
        # Snowflake's connector expects a `private_key` bytes object, not a
        # file path, so we read and deserialize the PEM/DER key here.
        if "private_key_path" in kwargs:
            from pathlib import Path

            from cryptography.exceptions import UnsupportedAlgorithm
            from cryptography.hazmat.backends import default_backend
            from cryptography.hazmat.primitives.serialization import (
                Encoding,
                NoEncryption,
                PrivateFormat,
                load_der_private_key,
                load_pem_private_key,
            )

            key_path = Path(str(kwargs.pop("private_key_path"))).expanduser()
            passphrase = kwargs.pop("private_key_passphrase", None)
            if passphrase is not None:
                passphrase = str(passphrase).encode()

            key_bytes = key_path.read_bytes()
            try:
                private_key = load_pem_private_key(
                    key_bytes, password=passphrase, backend=default_backend()
                )
            except (ValueError, UnsupportedAlgorithm):
                private_key = load_der_private_key(
                    key_bytes, password=passphrase, backend=default_backend()
                )

            kwargs["private_key"] = private_key.private_bytes(
                encoding=Encoding.DER,
                format=PrivateFormat.PKCS8,
                encryption_algorithm=NoEncryption(),
            )

        # Enable credential caching by default so SSO/MFA users aren't
        # re-prompted on every CLI invocation.  Users can disable with
        # client_store_temporary_credential = false in their connection config.
        kwargs.setdefault("client_store_temporary_credential", True)
        kwargs.setdefault("client_request_mfa_token", True)

        # Capture database/schema from config before connecting so we can
        # qualify information_schema queries without extra roundtrips.
        # Snowflake stores unquoted identifiers as uppercase.
        cfg_database = str(kwargs.get("database", "")).upper()
        cfg_schema = str(kwargs.get("schema", "")).upper()

        from querido.connectors.base import wrap_driver_error

        try:
            self.conn = snowflake.connector.connect(**kwargs)
        except snowflake.connector.Error as exc:
            raise wrap_driver_error(exc) from exc

        try:
            # ``supports_concurrent_queries`` is True, so profiling/template runs
            # issue per-column queries in parallel threads.  Track every in-flight
            # cursor in a set guarded by a lock so ``cancel()`` can best-effort
            # cancel all of them rather than whichever thread happened to win the
            # single-slot race.
            self._active_cursors: set[object] = set()
            self._active_cursors_lock = threading.Lock()
            self._columns_cache: dict[str, list[dict]] = {}

            # Use config values when available; fall back to querying the session
            # for any that are missing (needed for connections.toml where db/schema
            # are set externally, or partial configs with only one of the two).
            self._database: str = cfg_database
            self._schema: str = cfg_schema
            if not self._database or not self._schema:
                cursor = self.conn.cursor()
                try:
                    cursor.execute("select current_database(), current_schema()")
                    row = cursor.fetchone()
                    if not self._database:
                        self._database = row[0] if row and row[0] else ""
                    if not self._schema:
                        self._schema = row[1] if row and row[1] else ""
                finally:
                    cursor.close()

            # Validate database/schema before they reach information_schema SQL.
            from querido.connectors.base import validate_object_name

            if self._database:
                validate_object_name(self._database)
            if self._schema:
                validate_object_name(self._schema)
        except snowflake.connector.Error as exc:
            with suppress(Exception):
                self.conn.close()
            raise wrap_driver_error(exc) from exc
        except BaseException:
            with suppress(Exception):
                self.conn.close()
            raise

    def execute(self, sql: str, params: dict | tuple | None = None) -> list[dict]:
        import snowflake.connector  # type: ignore[import-not-found]

        from querido.connectors.base import wrap_driver_error

        cursor = self.conn.cursor()
        with self._active_cursors_lock:
            self._active_cursors.add(cursor)
        try:
            try:
                cursor.execute(sql, params)
            except snowflake.connector.Error as exc:
                raise wrap_driver_error(exc) from exc
            if cursor.description is None:
                return []
            try:
                return self._fetch_arrow(cursor)
            except (ImportError, NotImplementedError, RuntimeError):
                return self._fetch_standard(cursor)
        except KeyboardInterrupt:
            with suppress(Exception):
                cursor.cancel()
            raise
        finally:
            with self._active_cursors_lock:
                self._active_cursors.discard(cursor)
            cursor.close()

    def execute_arrow(self, sql: str, params: dict | tuple | None = None) -> object:
        """Execute SQL and return results as a PyArrow Table."""
        import pyarrow as pa
        import snowflake.connector  # type: ignore[import-not-found]

        from querido.connectors.base import wrap_driver_error

        cursor = self.conn.cursor()
        with self._active_cursors_lock:
            self._active_cursors.add(cursor)
        try:
            try:
                cursor.execute(sql, params)
            except snowflake.connector.Error as exc:
                raise wrap_driver_error(exc) from exc
            if cursor.description is None:
                return pa.table({})
            batches = list(cursor.fetch_arrow_batches())
            if not batches:
                return pa.table({})
            table = pa.concat_tables(batches)
            return table.rename_columns([c.lower() for c in table.column_names])
        except KeyboardInterrupt:
            with suppress(Exception):
                cursor.cancel()
            raise
        finally:
            with self._active_cursors_lock:
                self._active_cursors.discard(cursor)
            cursor.close()

    def _resolve_table(self, name: str) -> tuple[str, str, str]:
        """Parse a possibly-qualified table name into (database, schema, table).

        Supports:
          - ``table``               → (self._database, self._schema, TABLE)
          - ``schema.table``        → (self._database, SCHEMA, TABLE)
          - ``database.schema.table`` → (DATABASE, SCHEMA, TABLE)

        All components are uppercased (Snowflake convention) and validated.
        Raises ValueError with a helpful message when defaults are needed but
        not configured.
        """
        from querido.connectors.base import validate_object_name

        parts = name.split(".")
        if len(parts) == 1:
            if not self._database or not self._schema:
                missing = []
                if not self._database:
                    missing.append("'database'")
                if not self._schema:
                    missing.append("'schema'")
                raise ValueError(
                    f"Cannot resolve unqualified table name {name!r} — "
                    f"{' and '.join(missing)} not set. "
                    "Use a fully-qualified name (database.schema.table) or set "
                    f"{' and '.join(missing)} in your connection config."
                )
            database, schema, table = self._database, self._schema, parts[0]
        elif len(parts) == 2:
            if not self._database:
                raise ValueError(
                    f"Cannot resolve schema-qualified table name {name!r} — "
                    "'database' not set. "
                    "Use a fully-qualified name (database.schema.table) or set "
                    "'database' in your connection config."
                )
            database, schema, table = self._database, parts[0], parts[1]
        elif len(parts) == 3:
            database, schema, table = parts[0], parts[1], parts[2]
        else:
            raise ValueError(
                f"Invalid table reference: {name!r}. "
                "Expected 'table', 'schema.table', or 'database.schema.table'."
            )

        database, schema, table = database.upper(), schema.upper(), table.upper()
        validate_object_name(database)
        validate_object_name(schema)
        validate_object_name(table)
        return database, schema, table

    def get_tables(self, *, database: str | None = None, schema: str | None = None) -> list[dict]:
        """Return tables in the given (or default) database and schema.

        When *database* or *schema* are ``None`` the connector's defaults are
        used.  Raises ``ValueError`` if the required context is still missing.
        """
        from querido.connectors.base import validate_object_name

        db = str(database or self._database).upper()
        sch = str(schema or self._schema).upper()
        if not db or not sch:
            missing = []
            if not db:
                missing.append("'database'")
            if not sch:
                missing.append("'schema'")
            raise ValueError(
                f"Cannot list tables — {' and '.join(missing)} not set. "
                "Set them in your connection config or use a fully-qualified "
                "table name (database.schema.table)."
            )
        validate_object_name(db)
        validate_object_name(sch)

        from querido.sql.renderer import render_template

        sql = render_template(
            "connector/tables",
            self.dialect,
            database=db,
            placeholder=self.parameter_placeholder,
        )
        rows = self.execute(sql, (sch,))
        return [
            {
                "name": r["table_name"],
                "type": "view" if "VIEW" in r["table_type"] else "table",
            }
            for r in rows
        ]

    def get_columns(self, table: str) -> list[dict]:
        database, schema, tbl = self._resolve_table(table)
        cache_key = f"{database}.{schema}.{tbl}"
        if cache_key in self._columns_cache:
            return self._columns_cache[cache_key]
        from querido.connectors.base import quote_qualified_name

        quoted_database = quote_qualified_name(database)
        rows = self.execute(
            "select column_name, data_type, is_nullable, column_default, comment "
            f"from {quoted_database}.information_schema.columns "
            f"where table_schema = %s and table_name = %s "
            f"order by ordinal_position",
            (schema, tbl),
        )
        result = [
            {
                "name": r["column_name"],
                "type": r["data_type"],
                "nullable": r["is_nullable"] == "YES",
                "default": r["column_default"],
                "primary_key": False,
                "comment": r.get("comment") or None,
            }
            for r in rows
        ]
        self._columns_cache[cache_key] = result
        return result

    def get_table_comment(self, table: str) -> str | None:
        """Return the table comment from Snowflake, or None if not set."""
        database, schema, tbl = self._resolve_table(table)
        from querido.sql.renderer import render_template

        sql = render_template(
            "connector/table_comment",
            self.dialect,
            database=database,
            placeholder=self.parameter_placeholder,
        )
        rows = self.execute(sql, (schema, tbl))
        if rows and rows[0].get("comment"):
            return rows[0]["comment"]
        return None

    def get_view_definition(self, view: str) -> str | None:
        """Return the SQL definition of a view from information_schema.views."""
        database, schema, tbl = self._resolve_table(view)
        from querido.sql.renderer import render_template

        sql = render_template(
            "connector/view_definition",
            self.dialect,
            database=database,
            placeholder=self.parameter_placeholder,
        )
        rows = self.execute(sql, (schema, tbl))
        if rows and rows[0].get("view_definition"):
            return rows[0]["view_definition"]
        return None

    def get_row_count(self, table: str) -> int:
        """Return row count from Snowflake metadata (no scan).

        Uses ``information_schema.tables`` which Snowflake maintains
        automatically for base tables. ``row_count`` is **NULL for views**
        (and external/never-statted objects), so fall back to ``count(*)`` —
        the only reliable way to count a view — exactly as the DuckDB
        connector does.
        """
        database, schema, tbl = self._resolve_table(table)
        from querido.sql.renderer import render_template

        metadata_sql = render_template(
            "connector/row_count",
            self.dialect,
            database=database,
            placeholder=self.parameter_placeholder,
        )
        rows = self.execute(metadata_sql, (schema, tbl))
        if rows and rows[0].get("row_count") is not None:
            return rows[0].get("row_count", 0)
        # View / external table / unstatted object — metadata has no count.
        table_name = f"{database}.{schema}.{tbl}"
        counted = self.execute(render_template("count", self.dialect, table=table_name))
        return counted[0].get("cnt", 0) if counted else 0

    def get_table_row_counts(self, table_names: list[str]) -> dict[str, int]:
        """Return row counts for all tables in one metadata query.

        Uses ``information_schema.tables`` — no table scans.
        """
        from querido.connectors.base import validate_object_name

        if not table_names:
            return {}
        # All table names share the same database/schema context
        db = self._database
        sch = self._schema
        if not db or not sch:
            missing = []
            if not db:
                missing.append("'database'")
            if not sch:
                missing.append("'schema'")
            raise ValueError(
                f"Cannot count table rows — {' and '.join(missing)} not set. "
                "Set them in your connection config or use a fully-qualified "
                "table name (database.schema.table)."
            )
        validate_object_name(db)
        validate_object_name(sch)
        from querido.sql.renderer import render_template

        sql = render_template(
            "connector/row_counts",
            self.dialect,
            database=db,
            placeholder=self.parameter_placeholder,
        )
        rows = self.execute(sql, (sch,))
        # Preserve NULL (don't coerce to 0): ``row_count`` is NULL for views, so
        # a 0 here would be indistinguishable from a genuinely empty table.
        metadata = {r.get("table_name", ""): r.get("row_count") for r in rows}

        result: dict[str, int] = {}
        for name in table_names:
            count = metadata.get(name.upper())
            if count is not None:
                result[name] = count
            else:
                # View / missing from metadata — count it directly (matches DuckDB).
                result[name] = self.get_row_count(name)
        return result

    def sample_source(self, table: str, sample_size: int, *, row_count: int = 0) -> str:
        """Return a SQL source expression that samples *sample_size* rows.

        The table name is routed through :meth:`_resolve_table` so casing and
        qualification match ``get_columns`` / ``get_row_count``.

        Percentage sampling uses ``sample bernoulli`` (row-level), which is
        valid on **both tables and views**. ``sample system`` (block-level) is
        faster on very large base tables but Snowflake *rejects* it on views,
        and the only way to know an object is a base table is an extra
        ``information_schema`` round-trip on every sample. For a general-purpose
        exploration CLI that isn't worth it, so we default to the universally
        valid method. Fixed-size ``sample (n rows)`` for smaller tables already
        works on both tables and views.
        """
        if sample_size <= 0:
            raise ValueError(f"sample_size must be positive, got {sample_size}")
        database, schema, tbl = self._resolve_table(table)
        from querido.sql.renderer import render_template

        table_name = f"{database}.{schema}.{tbl}"
        pct = max(sample_size / row_count * 100, 0.01) if row_count > 10_000_000 else None
        return render_template(
            "connector/sample_source",
            self.dialect,
            table=table_name,
            sample_size=sample_size,
            percent=pct,
        ).strip()

    def cancel(self) -> None:
        """Best-effort cancel every in-flight query on this connection.

        Snowflake's ``cursor.cancel()`` only cancels the one cursor's query,
        so under the connector's own per-column concurrency there may be
        several cursors running at once.  Snapshot the tracked set under the
        lock and attempt each, swallowing per-cursor errors.
        """
        import contextlib

        with self._active_cursors_lock:
            cursors = list(self._active_cursors)
        for cursor in cursors:
            with contextlib.suppress(Exception):
                cursor.cancel()  # type: ignore[attr-defined]

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _fetch_arrow(self, cursor: object) -> list[dict]:
        import pyarrow as pa

        batches = list(cursor.fetch_arrow_batches())  # type: ignore[attr-defined]
        if not batches:
            return []
        table = pa.concat_tables(batches)
        table = table.rename_columns([c.lower() for c in table.column_names])
        return table.to_pylist()

    def _fetch_standard(self, cursor: object) -> list[dict]:
        desc = cursor.description  # type: ignore[union-attr]
        if desc is None:
            return []
        columns = [d[0].lower() for d in desc]
        rows = cursor.fetchall()  # type: ignore[attr-defined]
        return [dict(zip(columns, row, strict=True)) for row in rows]
