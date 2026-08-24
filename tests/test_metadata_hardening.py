import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from querido.cli.main import app
from querido.core.metadata import (
    get_metadata_dir,
    metadata_history_dir,
    metadata_path,
    metadata_table_lock,
    show_metadata,
)
from querido.core.metadata_write import FieldUpdate, apply_updates


def _write_doc(path: Path, connection: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"connection": connection, "table": "orders"}))


def test_direct_paths_with_same_stem_and_named_connection_are_isolated(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("QDO_METADATA_DIR", str(tmp_path / "metadata"))
    first = str(tmp_path / "one" / "shop.db")
    second = str(tmp_path / "two" / "shop.db")

    assert get_metadata_dir(first) != get_metadata_dir(second)
    assert get_metadata_dir(first) != get_metadata_dir("shop")
    assert get_metadata_dir(first).name.startswith("path-shop-")
    assert get_metadata_dir("shop").name == "shop"


@pytest.mark.parametrize("filename", ["shop.sqlite", "shop.sqlite3", "shop.parquet"])
def test_bare_local_file_names_use_canonical_path_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename: str
) -> None:
    monkeypatch.chdir(tmp_path)

    assert get_metadata_dir(filename).name.startswith("path-shop-")


def test_metadata_paths_encode_path_significant_named_connections(
    tmp_path: Path, monkeypatch
) -> None:
    metadata_root = tmp_path / "metadata"
    config_root = tmp_path / "config"
    config_root.mkdir()
    (config_root / "connections.toml").write_text(
        '[connections."../warehouse"]\ntype = "sqlite"\npath = "warehouse.db"\n'
    )
    monkeypatch.setenv("QDO_METADATA_DIR", str(metadata_root))
    monkeypatch.setenv("QDO_CONFIG", str(config_root))

    storage = get_metadata_dir("../warehouse")
    assert storage.parent == metadata_root
    assert storage.name.startswith("named-")
    with pytest.raises(ValueError, match="Invalid table name"):
        metadata_path("named", "../orders")


def test_path_like_named_connection_takes_precedence_over_direct_path_identity(
    tmp_path: Path, monkeypatch
) -> None:
    config_root = tmp_path / "config"
    config_root.mkdir()
    (config_root / "connections.toml").write_text(
        '[connections."warehouse.db"]\ntype = "sqlite"\npath = "/data/warehouse.db"\n'
    )
    monkeypatch.setenv("QDO_CONFIG", str(config_root))
    monkeypatch.chdir(tmp_path)

    assert get_metadata_dir("warehouse.db").name == "warehouse.db"


def test_legacy_direct_path_metadata_is_adopted_only_for_matching_identity(
    tmp_path: Path, monkeypatch
) -> None:
    base = tmp_path / "metadata"
    monkeypatch.setenv("QDO_METADATA_DIR", str(base))
    connection = str(tmp_path / "db" / "shop.db")
    legacy_doc = base / "shop" / "orders.yaml"
    _write_doc(legacy_doc, connection)

    adopted = metadata_path(connection, "orders")
    assert not adopted.exists()
    legacy_metadata = show_metadata(connection, "orders")
    assert legacy_metadata is not None
    assert legacy_metadata["table"] == "orders"
    assert legacy_doc.exists()
    with metadata_table_lock(connection, "orders"):
        pass
    assert adopted.exists()
    assert not legacy_doc.exists()
    adopted_metadata = show_metadata(connection, "orders")
    assert adopted_metadata is not None
    assert adopted_metadata["table"] == "orders"


@pytest.mark.parametrize("stored_connection", ["other", None])
def test_conflicting_or_ambiguous_legacy_metadata_fails(
    tmp_path: Path, monkeypatch, stored_connection: str | None
) -> None:
    base = tmp_path / "metadata"
    monkeypatch.setenv("QDO_METADATA_DIR", str(base))
    connection = str(tmp_path / "shop.db")
    legacy = base / "shop" / "orders.yaml"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(yaml.safe_dump({"connection": stored_connection, "table": "orders"}))

    with (
        pytest.raises(ValueError, match="cannot be safely adopted"),
        metadata_table_lock(connection, "orders"),
    ):
        pass


def test_normal_read_rejects_wrong_connection_identity(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("QDO_METADATA_DIR", str(tmp_path / "metadata"))
    path = metadata_path("named", "orders")
    _write_doc(path, "someone-else")

    with pytest.raises(ValueError, match="belongs to connection"):
        show_metadata("named", "orders")


@pytest.mark.parametrize("stored_table", ["wrong", None])
def test_normal_read_rejects_wrong_or_missing_table_identity(
    tmp_path: Path, monkeypatch, stored_table: str | None
) -> None:
    monkeypatch.setenv("QDO_METADATA_DIR", str(tmp_path / "metadata"))
    path = metadata_path("named", "orders")
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump({"connection": "named", "table": stored_table}))
    with pytest.raises(ValueError, match="table identity"):
        show_metadata("named", "orders")


def test_new_relative_direct_path_doc_has_canonical_identity(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db = Path("shop.db")
    with sqlite3.connect(db) as conn:
        conn.execute("create table orders (id integer)")
    result = CliRunner().invoke(app, ["metadata", "init", "-c", str(db), "-t", "orders"])
    assert result.exit_code == 0, result.output
    doc = yaml.safe_load(metadata_path(str(db), "orders").read_text())
    assert doc["connection"] == "shop.db"
    assert doc["connection_identity"] == str(db.resolve())


def test_relative_direct_path_legacy_is_not_adopted(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    legacy = tmp_path / ".qdo" / "metadata" / "shop" / "orders.yaml"
    _write_doc(legacy, "shop.db")
    assert not metadata_path("shop.db", "orders").exists()
    with pytest.raises(ValueError, match="ambiguous"), metadata_table_lock("shop.db", "orders"):
        pass


def test_absolute_request_rejects_relative_legacy_identity(tmp_path: Path, monkeypatch) -> None:
    base = tmp_path / "shared-metadata"
    monkeypatch.setenv("QDO_METADATA_DIR", str(base))
    requested = tmp_path / "project-b" / "data" / "shop.db"
    legacy = base / "shop" / "orders.yaml"
    _write_doc(legacy, "data/shop.db")

    with pytest.raises(ValueError, match="belongs to connection"):
        show_metadata(str(requested), "orders")
    with (
        pytest.raises(ValueError, match="cannot be safely adopted"),
        metadata_table_lock(str(requested), "orders"),
    ):
        pass
    assert legacy.exists()
    assert not metadata_path(str(requested), "orders").exists()


def test_concurrent_process_updates_preserve_both_fields_and_history(
    tmp_path: Path, monkeypatch
) -> None:
    metadata_root = tmp_path / "metadata"
    monkeypatch.setenv("QDO_METADATA_DIR", str(metadata_root))
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as conn:
        conn.execute("create table orders (id integer, status text, created_at timestamp)")
        conn.execute("insert into orders values (1, 'open', '2026-01-01')")

    result = CliRunner().invoke(app, ["metadata", "init", "-c", str(db), "-t", "orders"])
    assert result.exit_code == 0, result.output

    code = """
import sys
from querido.connectors.factory import create_connector
from querido.core.metadata_write import FieldUpdate, apply_updates
db, column, field = sys.argv[1:]
with create_connector({'type': 'sqlite', 'path': db}) as connector:
    apply_updates(connector, db, 'orders', [FieldUpdate(field, True, 0.9, column)], source=field)
"""
    env = os.environ.copy()
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(db), column, field],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for column, field in [("status", "likely_sparse"), ("created_at", "temporal")]
    ]
    results = [process.communicate(timeout=30) for process in processes]
    assert [process.returncode for process in processes] == [0, 0], results

    metadata = show_metadata(str(db), "orders")
    assert metadata is not None
    columns = {column["name"]: column for column in metadata["columns"]}
    assert columns["status"]["likely_sparse"]["value"] is True
    assert columns["created_at"]["temporal"]["value"] is True

    records = [
        json.loads(line)
        for line in (metadata_history_dir(str(db), "orders") / "history.jsonl")
        .read_text()
        .splitlines()
    ]
    writes = [record for record in records if record["command"].startswith("metadata write")]
    assert len(writes) == 2
    assert writes[0]["after_fingerprint"] == writes[1]["before_fingerprint"]
    assert writes[0]["after_fingerprint"] != writes[1]["after_fingerprint"]


def test_undo_restores_metadata_at_hashed_direct_path(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as conn:
        conn.execute("create table orders (id integer, status text)")
        conn.execute("insert into orders values (1, 'open')")

    runner = CliRunner()
    result = runner.invoke(app, ["metadata", "init", "-c", str(db), "-t", "orders"])
    assert result.exit_code == 0, result.output
    path = metadata_path(str(db), "orders")
    assert path.parent.name.startswith("path-shop-")
    prior = yaml.safe_load(path.read_text())

    result = runner.invoke(
        app,
        ["values", "-c", str(db), "-t", "orders", "-C", "status", "--write-metadata"],
    )
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(path.read_text()) != prior

    result = runner.invoke(app, ["metadata", "undo", "-c", str(db), "-t", "orders"])
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(path.read_text()) == prior


def test_interrupted_managed_write_recovers_live_doc_and_history(
    tmp_path: Path, monkeypatch
) -> None:
    from querido.connectors.sqlite import SQLiteConnector
    from querido.core import metadata as metadata_module

    monkeypatch.chdir(tmp_path)
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as conn:
        conn.execute("create table orders (id integer, status text)")
        conn.execute("insert into orders values (1, 'open')")

    runner = CliRunner()
    result = runner.invoke(app, ["metadata", "init", "-c", str(db), "-t", "orders"])
    assert result.exit_code == 0, result.output
    original_write_history = metadata_module._write_history_records
    failed = False

    def fail_once(connection: str, table: str, records: list[dict]) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("injected history failure")
        original_write_history(connection, table, records)

    monkeypatch.setattr(metadata_module, "_write_history_records", fail_once)
    with (
        SQLiteConnector(str(db)) as connector,
        pytest.raises(OSError, match="injected history failure"),
    ):
        apply_updates(
            connector,
            str(db),
            "orders",
            [FieldUpdate("likely_sparse", True, 0.9, "status")],
            source="quality",
        )

    with metadata_table_lock(str(db), "orders"):
        pass

    metadata = show_metadata(str(db), "orders")
    assert metadata is not None
    status = next(column for column in metadata["columns"] if column["name"] == "status")
    assert status["likely_sparse"]["value"] is True
    records = [
        json.loads(line)
        for line in (metadata_history_dir(str(db), "orders") / "history.jsonl")
        .read_text()
        .splitlines()
    ]
    assert records[-1]["command"] == "metadata write (quality)"
    assert not (metadata_path(str(db), "orders").parent / ".journals" / "orders.json").exists()


def test_interrupted_undo_recovers_restored_doc_and_history(tmp_path: Path, monkeypatch) -> None:
    from querido.core import metadata as metadata_module

    monkeypatch.chdir(tmp_path)
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as conn:
        conn.execute("create table orders (id integer, status text)")
        conn.execute("insert into orders values (1, 'open')")

    runner = CliRunner()
    result = runner.invoke(app, ["metadata", "init", "-c", str(db), "-t", "orders"])
    assert result.exit_code == 0, result.output
    path = metadata_path(str(db), "orders")
    before = path.read_text()
    result = runner.invoke(
        app,
        ["values", "-c", str(db), "-t", "orders", "-C", "status", "--write-metadata"],
    )
    assert result.exit_code == 0, result.output

    original_write_history = metadata_module._write_history_records
    failed = False

    def fail_once(connection: str, table: str, records: list[dict]) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("injected history failure")
        original_write_history(connection, table, records)

    monkeypatch.setattr(metadata_module, "_write_history_records", fail_once)
    with pytest.raises(OSError, match="injected history failure"):
        metadata_module.undo_metadata(str(db), "orders")

    with metadata_table_lock(str(db), "orders"):
        pass

    assert path.read_text() == before
    records = [
        json.loads(line)
        for line in (metadata_history_dir(str(db), "orders") / "history.jsonl")
        .read_text()
        .splitlines()
    ]
    assert len(records) == 1
    assert records[0]["command"] == "metadata init"
    assert not (path.parent / ".journals" / "orders.json").exists()
