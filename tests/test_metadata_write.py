"""Tests for --write-metadata on profile / values / quality (Phase 1.3)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import cast

import pytest
import yaml
from typer.testing import CliRunner

from querido.cli.main import app
from querido.core.metadata import metadata_path
from querido.core.metadata_write import (
    FieldUpdate,
    _is_human_field,
    apply_updates,
    derive_from_context,
    derive_from_profile,
    derive_from_quality,
    derive_from_values,
)
from querido.core.quality import QualityResult
from querido.core.values import ValuesResult

runner = CliRunner()


# ---------------------------------------------------------------------------
# Rule derivation (no connector required)
# ---------------------------------------------------------------------------


def test_derive_from_profile_flags_temporal_columns():
    stats = [
        {"column_name": "created_at", "column_type": "TIMESTAMP"},
        {"column_name": "name", "column_type": "VARCHAR"},
        {"column_name": "updated_date", "column_type": "DATE"},
        {"column_name": "amount_at", "column_type": "INTEGER"},  # not a temporal type
    ]
    col_info = [
        {"name": "created_at", "type": "TIMESTAMP"},
        {"name": "name", "type": "VARCHAR"},
        {"name": "updated_date", "type": "DATE"},
        {"name": "amount_at", "type": "INTEGER"},
    ]
    updates = derive_from_profile(stats, col_info)
    assert {u.column for u in updates} == {"created_at", "updated_date"}
    assert all(u.field == "temporal" and u.value is True for u in updates)
    assert all(u.confidence == 0.9 for u in updates)


def test_derive_from_values_low_cardinality_strings():
    result = {
        "column": "status",
        "distinct_count": 3,
        "truncated": False,
        "values": [
            {"value": "active", "count": 10},
            {"value": "inactive", "count": 5},
            {"value": "pending", "count": 1},
        ],
    }
    [upd] = derive_from_values(cast(ValuesResult, result))
    assert upd.field == "valid_values"
    assert upd.value == ["active", "inactive", "pending"]
    assert upd.confidence == 0.8


def test_derive_from_values_skips_high_cardinality():
    result = {
        "column": "email",
        "distinct_count": 5000,
        "truncated": True,
        "values": [{"value": "a@b.com", "count": 1}],
    }
    assert derive_from_values(cast(ValuesResult, result)) == []


def test_derive_from_values_skips_numeric():
    result = {
        "column": "age",
        "distinct_count": 3,
        "truncated": False,
        "values": [{"value": 25, "count": 10}, {"value": 30, "count": 5}],
    }
    assert derive_from_values(cast(ValuesResult, result)) == []


def test_derive_from_quality_flags_sparse_columns():
    result = {
        "columns": [
            {"name": "notes", "null_pct": 98.5},
            {"name": "name", "null_pct": 5.0},
            {"name": "nickname", "null_pct": 95.01},
            {"name": "title", "null_pct": 95.0},  # boundary — not sparse
        ]
    }
    updates = derive_from_quality(cast(QualityResult, result))
    assert {u.column for u in updates} == {"notes", "nickname"}
    assert all(u.field == "likely_sparse" and u.value is True for u in updates)


def test_derive_from_context_reuses_all_rule_sets():
    """context fuses the three rule sets: valid_values + likely_sparse + temporal."""
    result = {
        "columns": [
            # low-cardinality string whose sample covers every distinct value
            {
                "name": "status",
                "type": "VARCHAR",
                "distinct_count": 3,
                "null_pct": 0.0,
                "sample_values": ["active", "inactive", "pending"],
            },
            # sparse column (>95% null)
            {
                "name": "notes",
                "type": "VARCHAR",
                "distinct_count": 1,
                "null_pct": 98.5,
                "sample_values": ["only one"],
            },
            # temporal column
            {
                "name": "created_at",
                "type": "TIMESTAMP",
                "distinct_count": 100,
                "null_pct": 0.0,
                "sample_values": None,
            },
        ]
    }
    updates = derive_from_context(result)
    by_field = {(u.column, u.field): u for u in updates}
    assert by_field[("status", "valid_values")].value == ["active", "inactive", "pending"]
    assert by_field[("status", "valid_values")].confidence == 0.8
    assert by_field[("notes", "likely_sparse")].value is True
    assert by_field[("created_at", "temporal")].value is True


def test_derive_from_context_skips_partial_sample():
    """A top-K sample that doesn't cover every distinct value yields no valid_values."""
    result = {
        "columns": [
            {
                "name": "city",
                "type": "VARCHAR",
                "distinct_count": 50,
                "null_pct": 0.0,
                "sample_values": ["NYC", "LA", "SF"],  # only 3 of 50
            },
        ]
    }
    assert not any(u.field == "valid_values" for u in derive_from_context(result))


# ---------------------------------------------------------------------------
# Human field detection
# ---------------------------------------------------------------------------


def test_is_human_field_detects_plain_values():
    assert _is_human_field("A user table")
    assert _is_human_field(["a", "b"])
    assert _is_human_field({"value": True, "source": "human", "confidence": 1.0})


def test_is_human_field_detects_placeholders_as_empty():
    assert not _is_human_field("<description>")
    assert not _is_human_field("")
    assert not _is_human_field([])
    assert not _is_human_field(None)
    assert not _is_human_field({"value": True, "source": "profile", "confidence": 0.9})


# ---------------------------------------------------------------------------
# End-to-end CLI: `qdo profile --write-metadata`
# ---------------------------------------------------------------------------


def _make_db_with_temporal(tmp_path: Path) -> str:
    db = tmp_path / "shop.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT, created_at TIMESTAMP)")
    conn.executemany(
        "INSERT INTO orders VALUES (?, ?, ?)",
        [
            (1, "active", "2025-01-01T00:00:00"),
            (2, "active", "2025-01-02T00:00:00"),
            (3, "pending", "2025-01-03T00:00:00"),
        ],
    )
    conn.commit()
    conn.close()
    return str(db)


def test_profile_write_metadata_creates_yaml_with_provenance(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QDO_AUTHOR", "testbot")
    db = _make_db_with_temporal(tmp_path)

    result = runner.invoke(
        app,
        ["profile", "-c", db, "-t", "orders", "--write-metadata"],
    )
    assert result.exit_code == 0, result.output

    meta_file = metadata_path(db, "orders")
    assert meta_file.exists()
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}

    temporal = cols["created_at"]["temporal"]
    assert temporal == {
        "value": True,
        "source": "profile",
        "confidence": 0.9,
        "written_at": temporal["written_at"],
        "author": "testbot",
    }
    # non-temporal column should not receive the field
    assert "temporal" not in cols["status"]


def test_provenance_stores_iso_written_at_and_separate_session(tmp_path: Path, monkeypatch):
    """Regression (L4): written_at is always ISO; session name goes in its own field.

    Overloading a session name into ``written_at`` made the bundle-merge
    tie-break (lexicographic) meaningless, so the session is recorded separately
    and ``written_at`` always parses as an ISO-8601 timestamp.
    """
    from datetime import datetime

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QDO_AUTHOR", "testbot")
    monkeypatch.setenv("QDO_EXPERIMENTAL", "1")
    monkeypatch.setenv("QDO_SESSION", "my-investigation")
    db = _make_db_with_temporal(tmp_path)

    result = runner.invoke(app, ["profile", "-c", db, "-t", "orders", "--write-metadata"])
    assert result.exit_code == 0, result.output

    meta_file = metadata_path(db, "orders")
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}
    temporal = cols["created_at"]["temporal"]

    # written_at must parse as ISO-8601, not be the session name.
    assert temporal["written_at"] != "my-investigation"
    datetime.fromisoformat(temporal["written_at"])
    # session name recorded in its own field.
    assert temporal["session"] == "my-investigation"


def test_provenance_omits_session_when_unset(tmp_path: Path, monkeypatch):
    """No QDO_SESSION -> no ``session`` key in the provenance dict."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("QDO_SESSION", raising=False)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["profile", "-c", db, "-t", "orders", "--write-metadata"])
    meta_file = metadata_path(db, "orders")
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}
    assert "session" not in cols["created_at"]["temporal"]


def test_profile_write_metadata_is_idempotent(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["profile", "-c", db, "-t", "orders", "--write-metadata"])
    meta_file = metadata_path(db, "orders")
    first = meta_file.read_text()
    # YAML ordering is stable — re-running should produce the same result
    runner.invoke(app, ["profile", "-c", db, "-t", "orders", "--write-metadata"])
    # Only the `written_at` timestamp may change; structure is the same
    second = yaml.safe_load(meta_file.read_text())
    first_dict = yaml.safe_load(first)
    assert len(first_dict["columns"]) == len(second["columns"])
    for a, b in zip(first_dict["columns"], second["columns"], strict=True):
        assert a.get("name") == b.get("name")
        if "temporal" in a:
            assert a["temporal"]["value"] == b["temporal"]["value"]
            assert a["temporal"]["source"] == b["temporal"]["source"]


# ---------------------------------------------------------------------------
# End-to-end CLI: `qdo values --write-metadata`
# ---------------------------------------------------------------------------


def test_values_write_metadata_writes_valid_values(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    result = runner.invoke(
        app,
        [
            "values",
            "-c",
            db,
            "-t",
            "orders",
            "-C",
            "status",
            "--write-metadata",
        ],
    )
    assert result.exit_code == 0, result.output

    meta_file = metadata_path(db, "orders")
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}
    assert cols["status"]["valid_values"]["value"] == ["active", "pending"]
    assert cols["status"]["valid_values"]["source"] == "values"
    assert cols["status"]["valid_values"]["confidence"] == 0.8


# ---------------------------------------------------------------------------
# End-to-end CLI: `qdo quality --write-metadata`
# ---------------------------------------------------------------------------


def test_quality_write_metadata_writes_likely_sparse(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = tmp_path / "shop.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (id INTEGER, notes TEXT)")
    rows: list[tuple[int, str | None]] = [(i, None) for i in range(99)]
    rows.append((99, "only one note"))
    conn.executemany("INSERT INTO t VALUES (?, ?)", rows)
    conn.commit()
    conn.close()

    result = runner.invoke(
        app,
        ["quality", "-c", str(db), "-t", "t", "--write-metadata"],
    )
    assert result.exit_code == 0, result.output

    meta_file = metadata_path(str(db), "t")
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}
    assert cols["notes"]["likely_sparse"]["value"] is True
    assert cols["notes"]["likely_sparse"]["source"] == "quality"
    assert "likely_sparse" not in cols["id"]


# ---------------------------------------------------------------------------
# End-to-end CLI: `qdo context --write-metadata`
# ---------------------------------------------------------------------------


def test_context_write_metadata_writes_valid_values_with_provenance(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QDO_AUTHOR", "testbot")
    db = _make_db_with_temporal(tmp_path)

    result = runner.invoke(app, ["context", "-c", db, "-t", "orders", "--write-metadata"])
    assert result.exit_code == 0, result.output

    meta_file = metadata_path(db, "orders")
    assert meta_file.exists()
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}

    vv = cols["status"]["valid_values"]
    assert sorted(vv["value"]) == ["active", "pending"]
    assert vv["source"] == "context"
    assert vv["confidence"] == 0.8
    assert vv["author"] == "testbot"
    # temporal column captured too
    assert cols["created_at"]["temporal"]["value"] is True
    assert cols["created_at"]["temporal"]["source"] == "context"


def test_context_write_metadata_preserves_human_field(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])
    meta_file = metadata_path(db, "orders")
    meta = yaml.safe_load(meta_file.read_text())
    for col in meta["columns"]:
        if col["name"] == "status":
            col["valid_values"] = ["active", "inactive", "pending", "cancelled"]
    meta_file.write_text(yaml.safe_dump(meta))

    runner.invoke(app, ["context", "-c", db, "-t", "orders", "--write-metadata"])
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}
    assert cols["status"]["valid_values"] == [
        "active",
        "inactive",
        "pending",
        "cancelled",
    ]


def test_context_write_metadata_undo_reverts_write(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])
    meta_file = metadata_path(db, "orders")
    scaffold = yaml.safe_load(meta_file.read_text())

    runner.invoke(app, ["context", "-c", db, "-t", "orders", "--write-metadata"])
    changed = yaml.safe_load(meta_file.read_text())
    changed_cols = {c["name"]: c for c in changed["columns"]}
    assert "valid_values" in changed_cols["status"]

    result = runner.invoke(app, ["metadata", "undo", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output
    restored = yaml.safe_load(meta_file.read_text())
    assert restored == scaffold


# ---------------------------------------------------------------------------
# QDO_AUTO_CAPTURE env var
# ---------------------------------------------------------------------------


def test_auto_capture_env_triggers_context_write(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QDO_EXPERIMENTAL", "1")
    monkeypatch.setenv("QDO_AUTO_CAPTURE", "1")
    db = _make_db_with_temporal(tmp_path)

    result = runner.invoke(app, ["context", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output

    meta_file = metadata_path(db, "orders")
    assert meta_file.exists()
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}
    assert cols["status"]["valid_values"]["source"] == "context"


def test_auto_capture_env_triggers_values_write(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QDO_EXPERIMENTAL", "1")
    monkeypatch.setenv("QDO_AUTO_CAPTURE", "true")
    db = _make_db_with_temporal(tmp_path)

    result = runner.invoke(app, ["values", "-c", db, "-t", "orders", "-C", "status"])
    assert result.exit_code == 0, result.output

    meta_file = metadata_path(db, "orders")
    assert meta_file.exists()
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}
    assert cols["status"]["valid_values"]["source"] == "values"


def test_no_auto_capture_env_does_not_write(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("QDO_AUTO_CAPTURE", raising=False)
    db = _make_db_with_temporal(tmp_path)

    result = runner.invoke(app, ["context", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output

    meta_file = metadata_path(db, "orders")
    assert not meta_file.exists()


def test_auto_capture_env_is_inert_without_experimental_mode(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("QDO_EXPERIMENTAL", raising=False)
    monkeypatch.setenv("QDO_AUTO_CAPTURE", "1")
    db = _make_db_with_temporal(tmp_path)

    result = runner.invoke(app, ["context", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output
    assert not metadata_path(db, "orders").exists()


# ---------------------------------------------------------------------------
# Human field protection + --force
# ---------------------------------------------------------------------------


def test_write_metadata_preserves_human_fields(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    # First init metadata and hand-author valid_values on `status`
    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])
    meta_file = metadata_path(db, "orders")
    meta = yaml.safe_load(meta_file.read_text())
    for col in meta["columns"]:
        if col["name"] == "status":
            col["valid_values"] = ["active", "inactive", "pending", "cancelled"]
    meta_file.write_text(yaml.safe_dump(meta))

    # Run values --write-metadata (without --force) — should NOT overwrite
    runner.invoke(
        app,
        ["values", "-c", db, "-t", "orders", "-C", "status", "--write-metadata"],
    )
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}
    # Human value preserved
    assert cols["status"]["valid_values"] == [
        "active",
        "inactive",
        "pending",
        "cancelled",
    ]

    # With --force it should overwrite
    runner.invoke(
        app,
        [
            "values",
            "-c",
            db,
            "-t",
            "orders",
            "-C",
            "status",
            "--write-metadata",
            "--force",
        ],
    )
    meta = yaml.safe_load(meta_file.read_text())
    cols = {c["name"]: c for c in meta["columns"]}
    vv = cols["status"]["valid_values"]
    assert isinstance(vv, dict)
    assert vv["source"] == "values"
    assert vv["value"] == ["active", "pending"]


# ---------------------------------------------------------------------------
# Capture hint in rich output
# ---------------------------------------------------------------------------


def test_context_rich_shows_capture_hint_when_uncaptured(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    result = runner.invoke(app, ["context", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output
    assert "--write-metadata" in result.output


def test_context_rich_no_hint_when_already_captured(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    # Capture everything first.
    runner.invoke(app, ["context", "-c", db, "-t", "orders", "--write-metadata"])

    result = runner.invoke(app, ["context", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output
    assert "Capture:" not in result.output


# ---------------------------------------------------------------------------
# apply_updates — missing column produces a skip entry
# ---------------------------------------------------------------------------


def test_apply_updates_skips_unknown_column(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])

    from querido.connectors.factory import create_connector

    with create_connector({"type": "sqlite", "path": db}) as conn:
        summary = apply_updates(
            conn,
            db,
            "orders",
            [FieldUpdate(field="temporal", value=True, confidence=0.9, column="ghost")],
            source="profile",
        )
    assert summary["written"] == []
    assert summary["skipped"] == [
        {"column": "ghost", "field": "temporal", "reason": "column_not_found"}
    ]


@pytest.mark.parametrize(
    ("argv", "table"),
    [
        (
            ["profile", "-t", "orders", "--write-metadata", "--plan"],
            "orders",
        ),
        (
            ["values", "-t", "orders", "-C", "status", "--write-metadata", "--plan"],
            "orders",
        ),
        (
            ["quality", "-t", "t", "--write-metadata", "--plan"],
            "t",
        ),
    ],
)
def test_metadata_write_plan_previews_without_writing(
    tmp_path: Path,
    monkeypatch,
    argv: list[str],
    table: str,
):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    if argv[0] == "quality":
        db_path = tmp_path / "shop.db"
        conn = sqlite3.connect(db_path)
        conn.execute("DROP TABLE IF EXISTS t")
        conn.execute("CREATE TABLE t (id INTEGER, notes TEXT)")
        rows: list[tuple[int, str | None]] = [(i, None) for i in range(99)]
        rows.append((99, "only one note"))
        conn.executemany("INSERT INTO t VALUES (?, ?)", rows)
        conn.commit()
        conn.close()
        db = str(db_path)

    result = runner.invoke(app, ["-f", "json", argv[0], "-c", db, *argv[1:]])
    assert result.exit_code == 0, result.output

    payload = json.loads(result.output)["data"]
    summary = payload["metadata_write"]
    assert summary["applied"] is False
    assert not metadata_path(db, table).exists()


def test_metadata_undo_init_deletes_file(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])
    meta_file = metadata_path(db, "orders")
    assert meta_file.exists()

    result = runner.invoke(app, ["metadata", "undo", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output
    assert not meta_file.exists()


def test_metadata_undo_dry_run_does_not_modify_file(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])
    meta_file = metadata_path(db, "orders")
    before = meta_file.read_text()

    result = runner.invoke(
        app,
        ["metadata", "undo", "-c", db, "-t", "orders", "--dry-run"],
    )
    assert result.exit_code == 0, result.output
    assert meta_file.read_text() == before


def test_metadata_undo_restores_previous_snapshot_after_write_metadata(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])
    meta_file = metadata_path(db, "orders")
    scaffold = yaml.safe_load(meta_file.read_text())

    runner.invoke(
        app,
        ["values", "-c", db, "-t", "orders", "-C", "status", "--write-metadata"],
    )
    changed = yaml.safe_load(meta_file.read_text())
    changed_cols = {c["name"]: c for c in changed["columns"]}
    assert "valid_values" in changed_cols["status"]

    result = runner.invoke(app, ["metadata", "undo", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output
    restored = yaml.safe_load(meta_file.read_text())
    assert restored == scaffold


def test_metadata_undo_steps_two_reverts_init_and_write(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])
    runner.invoke(
        app,
        ["values", "-c", db, "-t", "orders", "-C", "status", "--write-metadata"],
    )

    meta_file = metadata_path(db, "orders")
    assert meta_file.exists()
    result = runner.invoke(app, ["metadata", "undo", "-c", db, "-t", "orders", "--steps", "2"])
    assert result.exit_code == 0, result.output
    assert not meta_file.exists()


def test_metadata_undo_refresh_restores_prior_machine_fields(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])
    meta_file = metadata_path(db, "orders")
    before = yaml.safe_load(meta_file.read_text())
    assert before["row_count"] == 3

    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO orders VALUES (?, ?, ?)", (4, "active", "2025-01-04T00:00:00"))
    conn.commit()
    conn.close()

    runner.invoke(app, ["metadata", "refresh", "-c", db, "-t", "orders"])
    refreshed = yaml.safe_load(meta_file.read_text())
    assert refreshed["row_count"] == 4

    result = runner.invoke(app, ["metadata", "undo", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output
    restored = yaml.safe_load(meta_file.read_text())
    assert restored["row_count"] == 3


def test_metadata_undo_json_envelope(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = _make_db_with_temporal(tmp_path)

    runner.invoke(app, ["metadata", "init", "-c", db, "-t", "orders"])
    result = runner.invoke(app, ["-f", "json", "metadata", "undo", "-c", db, "-t", "orders"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["command"] == "metadata undo"
    assert payload["data"]["table"] == "orders"
    assert payload["data"]["steps"] == 1
