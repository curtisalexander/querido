"""Metadata store — create, read, list, and refresh enriched table docs."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from collections import Counter
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from querido.core.metadata_field import (
    MACHINE_TABLE_FIELDS,
    REFRESH_PRESERVED_COLUMN_FIELDS,
    REFRESH_PRESERVED_TABLE_FIELDS,
    SURFACEABLE_COLUMN_FIELDS,
    is_provenance,
    is_wrapped_field,
    unwrap_field,
)

if TYPE_CHECKING:
    from querido.connectors.base import Connector

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)?")


@dataclass(frozen=True)
class MetadataSearchDoc:
    kind: str
    table: str
    column: str | None
    path: str
    excerpt: str
    term_freqs: Counter[str]
    length: int
    field_terms: dict[str, set[str]]


def get_metadata_dir(connection: str) -> Path:
    """Return the metadata directory for a connection.

    Defaults to ``.qdo/metadata/<connection>/`` in the current directory.
    Respects ``QDO_METADATA_DIR`` env var if set.

    File paths are sanitized to a safe directory name (basename without
    extension) to avoid nested directory issues.
    """
    base = _metadata_base()
    return base / _sanitize_connection_name(connection)


def _sanitize_connection_name(connection: str) -> str:
    """Convert a connection string to a safe directory name.

    Named connections pass through unchanged. File paths include a readable
    stem and a stable digest of their normalized absolute path.
    """
    if _is_direct_path(connection):
        normalized = _normalized_path(connection)
        digest = hashlib.sha256(normalized.encode()).hexdigest()[:10]
        return f"path-{Path(connection).stem}-{digest}"
    return connection


def _is_direct_path(connection: str) -> bool:
    return (
        "/" in connection or "\\" in connection or connection.endswith((".db", ".duckdb", ".ddb"))
    )


def _canonical_path(connection: str) -> str:
    return str(Path(connection).expanduser().resolve(strict=False))


def _normalized_path(connection: str) -> str:
    return os.path.normcase(_canonical_path(connection))


def _metadata_base() -> Path:
    base = os.environ.get("QDO_METADATA_DIR")
    return Path(base) if base else Path(".qdo") / "metadata"


def _connection_matches(stored: object, requested: str) -> bool:
    if not isinstance(stored, str):
        return False
    if _is_direct_path(requested):
        if not _is_direct_path(stored) or not Path(stored).is_absolute():
            return False
        return _normalized_path(stored) == _normalized_path(requested)
    return stored == requested


def _legacy_metadata_dir(connection: str) -> Path | None:
    if not _is_direct_path(connection) or not Path(connection).is_absolute():
        return None
    return _metadata_base() / Path(connection).stem


def _adopt_legacy_metadata(connection: str, base: Path, destination: Path) -> None:
    legacy = base / Path(connection).stem
    if not legacy.exists() or legacy == destination:
        return
    lock = base / "_migration_locks" / f"{Path(connection).stem}.lock"
    with _file_lock(lock):
        if not legacy.exists():
            return
        paths = sorted(legacy.glob("*.yaml"))
        docs = [read_table_doc(path) for path in paths]
        if not docs or any(
            not isinstance(doc, dict)
            or not _connection_matches(
                doc.get("connection_identity", doc.get("connection")), connection
            )
            or not isinstance(doc.get("table"), str)
            or not doc["table"]
            or doc["table"] != path.stem
            for path, doc in zip(paths, docs, strict=True)
        ):
            raise ValueError(
                f"Legacy metadata directory {legacy} cannot be safely adopted for {connection!r}; "
                "its stored connection identity is missing or conflicting. Move it manually."
            )
        if destination.exists():
            raise ValueError(
                f"Both legacy and current metadata directories exist for {connection!r}; "
                "refusing an ambiguous migration."
            )
        legacy_history = _history_base() / Path(connection).stem
        destination_history = _history_base() / _sanitize_connection_name(connection)
        if legacy_history.exists() and destination_history.exists():
            raise ValueError("Both legacy and current metadata history directories exist.")
        if legacy_history.exists():
            destination_history.parent.mkdir(parents=True, exist_ok=True)
            os.replace(legacy_history, destination_history)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(legacy, destination)


def _adopt_legacy_for_mutation(connection: str) -> None:
    if not _is_direct_path(connection):
        return
    if not Path(connection).is_absolute():
        legacy = _metadata_base() / Path(connection).stem
        if legacy.exists():
            raise ValueError(
                "Relative direct-path legacy metadata is ambiguous; move it manually."
            )
        return
    _adopt_legacy_metadata(connection, _metadata_base(), get_metadata_dir(connection))


def metadata_path(connection: str, table: str) -> Path:
    """Return the path to a table's metadata YAML file."""
    return get_metadata_dir(connection) / f"{table}.yaml"


def metadata_history_dir(connection: str, table: str) -> Path:
    """Return the history directory for a table's metadata file."""
    safe_name = _sanitize_connection_name(connection)
    return _history_base() / safe_name / table


def _history_base() -> Path:
    base = os.environ.get("QDO_METADATA_DIR")
    return Path(base) / "_history" if base else Path(".qdo") / "metadata_history"


@contextmanager
def _file_lock(path: Path):
    """Hold an advisory cross-process lock backed only by the standard library."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        empty = path.stat().st_size == 0
    except FileNotFoundError:
        empty = True
    if empty:
        try:
            with path.open("ab") as initializer:
                initializer.write(b"0")
                initializer.flush()
        except PermissionError:
            if path.stat().st_size == 0:
                raise
    with path.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def metadata_table_lock(connection: str, table: str):
    """Serialize one table's document and history mutations across processes."""
    _adopt_legacy_for_mutation(connection)
    lock = get_metadata_dir(connection) / ".locks" / f"{table}.lock"
    with _file_lock(lock):
        _recover_journal(connection, table)
        yield


def undo_metadata(
    connection: str,
    table: str,
    *,
    steps: int = 1,
    dry_run: bool = False,
    force: bool = False,
) -> dict:
    """Undo the last *steps* qdo-managed metadata writes for one table."""
    if steps <= 0:
        raise ValueError("--steps must be greater than 0.")

    if dry_run:
        return _undo_metadata_unlocked(connection, table, steps=steps, dry_run=True, force=force)
    with metadata_table_lock(connection, table):
        return _undo_metadata_unlocked(
            connection, table, steps=steps, dry_run=dry_run, force=force
        )


def _undo_metadata_unlocked(
    connection: str, table: str, *, steps: int, dry_run: bool, force: bool
) -> dict:
    path = metadata_path(connection, table)
    records = _read_history_records(connection, table)
    if not records:
        raise ValueError(
            f"No metadata undo history for {connection}/{table}. "
            "Only qdo-managed metadata writes can be undone."
        )
    if steps > len(records):
        raise ValueError(
            f"Cannot undo {steps} step(s) for {connection}/{table}; only {len(records)} "
            "qdo-managed write(s) are recorded."
        )

    target = records[-steps:]
    earliest = target[0]
    latest = target[-1]
    current_exists = path.exists()
    current_text = path.read_text(encoding="utf-8") if current_exists else None
    current_fingerprint = _fingerprint_text(current_text)
    expected_fingerprint = latest.get("after_fingerprint")
    if (
        not force
        and isinstance(expected_fingerprint, str)
        and current_fingerprint != expected_fingerprint
    ):
        raise ValueError(
            f"Metadata file has changed since the last qdo-managed write: {path}. "
            "Re-run with --force to restore the recorded snapshot."
        )

    restore_exists = bool(earliest.get("before_exists"))
    snapshot_rel = earliest.get("before_snapshot_path")
    restore_path = metadata_history_dir(connection, table) / str(snapshot_rel or "")
    restore_text: str | None = None
    if restore_exists:
        try:
            restore_text = restore_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(
                f"Metadata undo snapshot is missing for {connection}/{table}: {restore_path}"
            ) from exc

    summary = {
        "connection": connection,
        "table": table,
        "path": str(path),
        "steps": steps,
        "dry_run": dry_run,
        "restored": "delete" if not restore_exists else "snapshot",
        "writes_undone": [
            {
                "timestamp": record.get("timestamp"),
                "command": record.get("command"),
                "session": record.get("session"),
            }
            for record in reversed(target)
        ],
    }

    if dry_run:
        return summary

    _commit_journal(
        connection,
        table,
        live_text=restore_text if restore_exists else None,
        records=records[:-steps],
        snapshots={},
    )
    return summary


def init_metadata(
    connector: Connector,
    connection: str,
    table: str,
    *,
    sample_values: int = 3,
    force: bool = False,
) -> dict:
    """Generate and write a metadata YAML file for a table.

    Returns the metadata dict that was written.
    Raises FileExistsError if the file already exists (unless *force*).
    """
    from querido.core.template import get_template

    template = get_template(connector, table, sample_values=sample_values)

    # Build the YAML-ready dict
    meta = _template_to_metadata(template, connection)

    path = metadata_path(connection, table)
    with metadata_table_lock(connection, table):
        if path.exists() and not force:
            raise FileExistsError(f"Metadata already exists: {path}\nUse --force to overwrite.")
        _write_managed_unlocked(connection, table, meta, command="metadata init")
    return meta


def show_metadata(connection: str, table: str) -> dict | None:
    """Read stored metadata for a table. Returns None if not found."""
    path = _read_metadata_path(connection, table)
    if not path.exists():
        return None
    return read_connection_doc(path, connection)


def load_column_metadata(connection: str, table: str) -> dict[str, dict]:
    """Return stored per-column metadata for *table* as a name → fields map.

    Reads the table's YAML (if any) and returns ``{column_name: {field: value}}``
    for fields in :data:`SURFACEABLE_COLUMN_FIELDS` that are present and
    non-placeholder.  Provenance-wrapped values are unwrapped to plain form.

    This is the reader half of the compounding loop: ``profile``, ``quality``,
    ``values``, and ``context`` call it so earlier ``--write-metadata`` runs
    actually influence subsequent scans.

    Returns ``{}`` if the YAML is missing or has no surfaceable fields.
    """
    meta = show_metadata(connection, table)
    if not meta:
        return {}
    result: dict[str, dict] = {}
    for col in meta.get("columns") or []:
        if not isinstance(col, dict):
            continue
        name = col.get("name")
        if not isinstance(name, str):
            continue
        entry: dict = {}
        for field in SURFACEABLE_COLUMN_FIELDS:
            if field not in col:
                continue
            unwrapped = unwrap_field(col.get(field))
            if unwrapped is None:
                continue
            entry[field] = unwrapped
        if entry:
            result[name] = entry
    return result


def load_authoritative_valid_values(connection: str, table: str) -> dict[str, list]:
    """Return valid-value constraints approved for quality enforcement.

    Plain lists are human-authored and authoritative. Provenance-wrapped lists
    are authoritative only at confidence 1.0 or greater; lower-confidence
    captures remain observations surfaced by :func:`load_column_metadata`.
    """
    meta = show_metadata(connection, table)
    if not meta:
        return {}
    result: dict[str, list] = {}
    for col in meta.get("columns") or []:
        if not isinstance(col, dict) or not isinstance(col.get("name"), str):
            continue
        stored = col.get("valid_values")
        authoritative = not is_wrapped_field(stored)
        if is_provenance(stored):
            confidence = stored.get("confidence")
            authoritative = isinstance(confidence, (int, float)) and confidence >= 1.0
        values = unwrap_field(stored)
        if authoritative and isinstance(values, list) and values:
            result[col["name"]] = values
    return result


def list_metadata(connection: str) -> list[dict]:
    """List all stored metadata files for a connection.

    ``completeness`` is the same composite score used by ``metadata score``
    (column descriptions + valid_values + freshness), expressed as 0-100.
    Reporting the same number here avoids the trap where ``suggest --apply``
    writes real fields and ``metadata list`` still reads 0%.
    """
    from querido.core.metadata_score import score_table

    meta_dir = get_metadata_read_dir(connection)
    if not meta_dir.exists():
        return []

    results = []
    for yaml_file in sorted(meta_dir.glob("*.yaml")):
        meta = read_connection_doc(yaml_file, connection)
        if meta is None:
            continue
        mtime = yaml_file.stat().st_mtime
        scored = score_table(meta, mtime=mtime)
        results.append(
            {
                "table": yaml_file.stem,
                "path": str(yaml_file),
                "last_modified": mtime,
                "completeness": round(100.0 * scored.get("score", 0.0), 1),
            }
        )
    return results


def search_metadata(
    connection: str,
    query: str,
    *,
    limit: int = 5,
) -> dict:
    """Search stored metadata documents for semantic-ish matches.

    The MVP is deterministic and local-only: it indexes stored YAML files and
    ranks table-level and column-level documents by weighted lexical overlap.
    """
    docs, file_count = _build_metadata_search_docs(connection)
    query_terms = _tokenize(query)
    doc_count = len(docs)
    avgdl = sum(doc.length for doc in docs) / doc_count if docs else 0.0
    doc_freqs = _document_frequencies(docs)

    results = []
    for doc in docs:
        score = _bm25_score(query_terms, doc, doc_freqs, avgdl, doc_count)
        score += _phrase_bonus(query, doc)
        if score <= 0:
            continue
        results.append(
            {
                "kind": doc.kind,
                "table": doc.table,
                "column": doc.column,
                "score": round(score, 3),
                "matched_terms": [term for term in query_terms if term in doc.term_freqs],
                "rationale": _build_search_rationale(query_terms, doc),
                "excerpt": doc.excerpt,
                "path": doc.path,
            }
        )

    results.sort(
        key=lambda item: (
            -float(item["score"]),
            str(item["table"]),
            str(item.get("column") or ""),
            str(item["kind"]),
        )
    )
    limited = results[: max(limit, 0)]
    return {
        "connection": connection,
        "query": query,
        "metadata_file_count": file_count,
        "searched_document_count": len(docs),
        "result_count": len(limited),
        "results": limited,
    }


def refresh_metadata(
    connector: Connector,
    connection: str,
    table: str,
    *,
    sample_values: int = 3,
) -> dict:
    """Re-run inspect/profile and update machine fields, preserving human fields.

    Returns the updated metadata dict.
    Raises FileNotFoundError if no existing metadata to refresh.
    """
    from querido.core.template import get_template

    template = get_template(connector, table, sample_values=sample_values)
    fresh = _template_to_metadata(template, connection)

    path = metadata_path(connection, table)
    with metadata_table_lock(connection, table):
        if not path.exists():
            raise FileNotFoundError(
                f"No metadata to refresh: {path}\nRun 'qdo metadata init' first."
            )
        existing = read_connection_doc(path, connection) or {}
        merged = _merge_metadata(existing, fresh)
        _write_managed_unlocked(connection, table, merged, command="metadata refresh")
    return merged


def _build_metadata_search_docs(connection: str) -> tuple[list[MetadataSearchDoc], int]:
    meta_dir = get_metadata_read_dir(connection)
    if not meta_dir.exists():
        return [], 0

    docs: list[MetadataSearchDoc] = []
    yaml_files = sorted(meta_dir.glob("*.yaml"))
    for yaml_file in yaml_files:
        meta = read_connection_doc(yaml_file, connection)
        if not isinstance(meta, dict):
            continue
        path_str = str(yaml_file)
        table = str(meta.get("table") or yaml_file.stem)

        table_desc = _stringify_search_value(meta.get("table_description"))
        notes = _stringify_search_value(meta.get("notes"))
        owner = _stringify_search_value(meta.get("data_owner"))
        update_frequency = _stringify_search_value(meta.get("update_frequency"))
        table_comment = _stringify_search_value(meta.get("table_comment"))

        docs.append(
            _build_search_doc(
                kind="table",
                table=table,
                column=None,
                path=path_str,
                excerpt=_build_table_excerpt(
                    table_desc=table_desc,
                    owner=owner,
                    update_frequency=update_frequency,
                    notes=notes,
                    table_comment=table_comment,
                ),
                weighted_terms=(
                    _tokenize(table) * 6
                    + _tokenize(table_desc) * 5
                    + _tokenize(owner) * 3
                    + _tokenize(update_frequency) * 2
                    + _tokenize(table_comment) * 2
                    + _tokenize(notes) * 3
                ),
                field_terms={
                    "table": set(_tokenize(table)),
                    "description": set(_tokenize(table_desc)),
                    "owner": set(_tokenize(owner)),
                    "frequency": set(_tokenize(update_frequency)),
                    "notes": set(_tokenize(notes)),
                },
            )
        )

        for column_meta in meta.get("columns") or []:
            if not isinstance(column_meta, dict):
                continue
            column = column_meta.get("name")
            if not isinstance(column, str) or not column:
                continue
            description = _stringify_search_value(column_meta.get("description"))
            valid_values = _stringify_search_value(column_meta.get("valid_values"))
            pii = _stringify_search_value(column_meta.get("pii"))
            column_type = _stringify_search_value(column_meta.get("type"))
            docs.append(
                _build_search_doc(
                    kind="column",
                    table=table,
                    column=column,
                    path=path_str,
                    excerpt=_build_column_excerpt(
                        column=column,
                        column_type=column_type,
                        description=description,
                        valid_values=valid_values,
                        pii=pii,
                    ),
                    weighted_terms=(
                        _tokenize(column) * 6
                        + _tokenize(table) * 3
                        + _tokenize(description) * 5
                        + _tokenize(valid_values) * 4
                        + _tokenize(column_type) * 2
                        + _tokenize(pii) * 4
                    ),
                    field_terms={
                        "table": set(_tokenize(table)),
                        "column": set(_tokenize(column)),
                        "description": set(_tokenize(description)),
                        "valid_values": set(_tokenize(valid_values)),
                        "pii": set(_tokenize(pii)),
                        "type": set(_tokenize(column_type)),
                    },
                )
            )

    return docs, len(yaml_files)


def _build_search_doc(
    *,
    kind: str,
    table: str,
    column: str | None,
    path: str,
    excerpt: str,
    weighted_terms: list[str],
    field_terms: dict[str, set[str]],
) -> MetadataSearchDoc:
    term_freqs = Counter(weighted_terms)
    return MetadataSearchDoc(
        kind=kind,
        table=table,
        column=column,
        path=path,
        excerpt=excerpt,
        term_freqs=term_freqs,
        length=sum(term_freqs.values()),
        field_terms=field_terms,
    )


def _build_table_excerpt(
    *,
    table_desc: str,
    owner: str,
    update_frequency: str,
    notes: str,
    table_comment: str,
) -> str:
    parts = [table_desc]
    if owner:
        parts.append(f"Owner: {owner}")
    if update_frequency:
        parts.append(f"Update: {update_frequency}")
    if notes:
        parts.append(notes)
    if table_comment:
        parts.append(f"Comment: {table_comment}")
    return " | ".join(part for part in parts if part) or "No table description yet."


def _build_column_excerpt(
    *,
    column: str,
    column_type: str,
    description: str,
    valid_values: str,
    pii: str,
) -> str:
    parts = [f"{column} ({column_type})" if column_type else column]
    if description:
        parts.append(description)
    if valid_values:
        parts.append(f"Valid values: {valid_values}")
    if pii:
        parts.append(f"PII: {pii}")
    return " | ".join(part for part in parts if part)


def _stringify_search_value(value: object) -> str:
    unwrapped = unwrap_field(value)
    if unwrapped is None:
        return ""
    if isinstance(unwrapped, bool):
        return "pii sensitive true" if unwrapped else "pii sensitive false"
    if isinstance(unwrapped, list):
        return ", ".join(str(item) for item in unwrapped if item is not None)
    return str(unwrapped)


def _tokenize(text: str) -> list[str]:
    terms: list[str] = []
    for token in _TOKEN_RE.findall(text.lower()):
        terms.append(token)
        if "-" in token or "_" in token:
            terms.extend(part for part in re.split(r"[-_]", token) if part and part != token)
    return terms


def _document_frequencies(docs: list[MetadataSearchDoc]) -> Counter[str]:
    doc_freqs: Counter[str] = Counter()
    for doc in docs:
        doc_freqs.update(doc.term_freqs.keys())
    return doc_freqs


def _bm25_score(
    query_terms: list[str],
    doc: MetadataSearchDoc,
    doc_freqs: Counter[str],
    avgdl: float,
    doc_count: int,
) -> float:
    if not query_terms or not doc.length or avgdl <= 0:
        return 0.0

    score = 0.0
    query_counts = Counter(query_terms)
    total_docs = max(doc_count, 1)
    for term, qf in query_counts.items():
        tf = doc.term_freqs.get(term, 0)
        if not tf:
            continue
        df = doc_freqs.get(term, 0)
        idf = math.log(1.0 + ((total_docs - df + 0.5) / (df + 0.5)))
        denom = tf + 1.5 * (1.0 - 0.75 + 0.75 * (doc.length / avgdl))
        score += qf * idf * ((tf * 2.5) / denom)
    return score


def _phrase_bonus(query: str, doc: MetadataSearchDoc) -> float:
    query_lc = query.lower().strip()
    if not query_lc:
        return 0.0

    bonus = 0.0
    table_lc = doc.table.lower()
    column_lc = (doc.column or "").lower()
    excerpt_lc = doc.excerpt.lower()

    if query_lc == table_lc or (column_lc and query_lc == column_lc):
        bonus += 8.0
    if query_lc in table_lc or (column_lc and query_lc in column_lc):
        bonus += 3.0
    if query_lc in excerpt_lc:
        bonus += 2.0

    matched_name_terms = len(set(_tokenize(query)) & (doc.field_terms.get("table", set())))
    matched_name_terms += len(set(_tokenize(query)) & (doc.field_terms.get("column", set())))
    bonus += matched_name_terms * 0.8
    return bonus


def _build_search_rationale(query_terms: list[str], doc: MetadataSearchDoc) -> str:
    reasons: list[str] = []
    for field, label in (
        ("column", "column name"),
        ("table", "table name"),
        ("description", "description"),
        ("valid_values", "valid values"),
        ("owner", "owner"),
        ("notes", "notes"),
        ("pii", "PII flag"),
    ):
        matched = sorted(set(query_terms) & doc.field_terms.get(field, set()))
        if matched:
            reasons.append(f"{label}: {', '.join(matched)}")
    return "; ".join(reasons[:3]) or "General metadata match."


def _template_to_metadata(template: dict, connection: str) -> dict:
    """Convert a get_template() result to the metadata YAML structure."""
    columns = []
    for col in template.get("columns", []):
        entry: dict = {
            "name": col.get("name", ""),
            "type": col.get("type", ""),
            "nullable": col.get("nullable", False),
            "primary_key": col.get("primary_key", False),
            # Human fields — placeholders
            "description": col.get("comment", "") or "<description>",
            # Machine fields
            "distinct_count": col.get("distinct_count"),
            "null_count": col.get("null_count"),
            "null_pct": col.get("null_pct"),
            "min_val": col.get("min_val"),
            "max_val": col.get("max_val"),
            "sample_values": col.get("sample_values", ""),
        }
        columns.append(entry)

    result = {
        "table": template.get("table", ""),
        "connection": connection,
        "row_count": template.get("row_count", 0),
        "table_comment": template.get("table_comment", ""),
        # Human fields — placeholders
        "table_description": "<description>",
        "data_owner": "<data_owner>",
        "update_frequency": "<update_frequency>",
        "notes": "",
        "columns": columns,
    }
    if _is_direct_path(connection):
        result["connection_identity"] = _canonical_path(connection)
    return result


def _merge_metadata(existing: dict, fresh: dict) -> dict:
    """Merge fresh machine data while preserving the refresh-policy fields."""
    merged = dict(existing)

    # Update machine table fields
    for key in MACHINE_TABLE_FIELDS:
        if key in fresh:
            merged[key] = fresh.get(key)

    # Preserve table policy fields — refresh re-profiles machine fields and
    # keeps existing authored values untouched, including placeholders.
    # Only seed a key that is entirely absent from the existing metadata.
    for key in REFRESH_PRESERVED_TABLE_FIELDS:
        if key not in merged:
            merged[key] = fresh.get(key, "")

    # Merge columns
    existing_cols = {c.get("name", ""): c for c in existing.get("columns", [])}
    fresh_cols = fresh.get("columns", [])

    merged_cols = []
    for fc in fresh_cols:
        name = fc.get("name", "")
        ec = existing_cols.get(name, {})

        col = dict(fc)
        # Preserve column policy fields from existing.
        for key in REFRESH_PRESERVED_COLUMN_FIELDS:
            if key in ec:
                col[key] = ec.get(key)

        merged_cols.append(col)

    merged["columns"] = merged_cols
    return merged


#: On-disk schema version stamped into every table-metadata YAML document.
#: Bump when the document shape changes incompatibly; ``read_table_doc``
#: refuses documents newer than this so a future qdo can migrate them
#: explicitly instead of this version silently misreading them.
METADATA_SCHEMA_VERSION = 1


def write_table_doc(path: Path, doc: dict) -> None:
    """Write a table-metadata document with ``schema_version`` stamped first.

    All table-doc writers (init, refresh, ``--write-metadata``, bundle import)
    go through here so every document on disk carries its schema version.
    """
    stamped = {"schema_version": METADATA_SCHEMA_VERSION}
    stamped.update({k: v for k, v in doc.items() if k != "schema_version"})
    _write_yaml(path, stamped)


def read_table_doc(path: Path) -> dict | None:
    """Read a table-metadata document, refusing newer schema versions.

    A missing ``schema_version`` means a pre-versioning document and is read
    as version 1. A version newer than this qdo understands raises, so the
    document is never silently misread.
    """
    doc = _read_yaml(path)
    if not isinstance(doc, dict):
        return None
    raw = doc.get("schema_version", METADATA_SCHEMA_VERSION)
    try:
        found = int(str(raw))
    except ValueError:
        found = METADATA_SCHEMA_VERSION
    if found > METADATA_SCHEMA_VERSION:
        raise ValueError(
            f"Metadata file {path.name} uses schema_version {found}, but this qdo "
            f"only understands up to {METADATA_SCHEMA_VERSION}. Upgrade qdo to read it."
        )
    return doc


def read_connection_doc(path: Path, connection: str) -> dict | None:
    """Read a metadata document and reject a conflicting stored identity."""
    doc = read_table_doc(path)
    identity = doc.get("connection_identity", doc.get("connection")) if doc is not None else None
    expected_table = path.stem
    if doc is not None and not _connection_matches(identity, connection):
        raise ValueError(
            f"Metadata file {path} belongs to connection {identity!r}, "
            f"not requested connection {connection!r}."
        )
    if doc is not None and (
        not isinstance(doc.get("table"), str) or not doc["table"] or doc["table"] != expected_table
    ):
        raise ValueError(f"Metadata file {path} has invalid table identity {doc.get('table')!r}.")
    return doc


def _read_metadata_path(connection: str, table: str) -> Path:
    current = metadata_path(connection, table)
    if current.exists():
        return current
    legacy = _legacy_metadata_dir(connection)
    candidate = legacy / f"{table}.yaml" if legacy is not None else current
    if candidate.exists():
        read_connection_doc(candidate, connection)
        return candidate
    return current


def get_metadata_read_dir(connection: str) -> Path:
    """Return current metadata, or validated legacy metadata, without migrating it."""
    current = get_metadata_dir(connection)
    if current.exists():
        return current
    legacy = _legacy_metadata_dir(connection)
    if legacy is None or not legacy.exists():
        return current
    for path in legacy.glob("*.yaml"):
        read_connection_doc(path, connection)
    return legacy


def _write_yaml(path: Path, data: dict) -> None:
    """Write a dict as YAML to *path* atomically.

    Writes to a temp file in the same directory and ``os.replace``s it over the
    target so an interrupt or disk-full mid-write can't truncate the user's live
    metadata (the same corruption window the session log closes).
    """
    import tempfile

    import yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.dump(
                data,
                f,
                default_flow_style=False,
                sort_keys=False,
                allow_unicode=True,
            )
        os.replace(tmp_path, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp_path)
        raise


def _write_text_atomic(path: Path, text: str) -> None:
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_path, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp_path)
        raise


def _read_yaml(path: Path) -> dict | None:
    """Read a YAML file and return its contents as a dict."""
    import yaml

    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    except (OSError, yaml.YAMLError):
        return None


def _history_log_path(connection: str, table: str) -> Path:
    return metadata_history_dir(connection, table) / "history.jsonl"


def _read_history_records(connection: str, table: str) -> list[dict]:
    path = _history_log_path(connection, table)
    if not path.exists():
        return []
    records: list[dict] = []
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(payload, dict):
                    records.append(payload)
    except OSError:
        return []
    return records


def _write_history_records(connection: str, table: str, records: list[dict]) -> None:
    path = _history_log_path(connection, table)
    _write_text_atomic(path, "".join(json.dumps(record) + "\n" for record in records))


def _write_managed_unlocked(connection: str, table: str, doc: dict, *, command: str) -> None:
    from querido.core.session import active_session_name

    path = metadata_path(connection, table)
    before_text = path.read_text(encoding="utf-8") if path.exists() else None
    doc = {"schema_version": doc.get("schema_version", METADATA_SCHEMA_VERSION), **doc}
    if _is_direct_path(connection):
        doc["connection_identity"] = _canonical_path(connection)
    else:
        doc.pop("connection_identity", None)
    import yaml

    after_text = yaml.dump(doc, default_flow_style=False, sort_keys=False, allow_unicode=True)
    records = _read_history_records(connection, table)
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    snapshot_name = (
        f"{len(records) + 1:04d}-{timestamp.replace(':', '').replace('+00:00', 'Z')}.yaml"
    )
    records.append(
        {
            "timestamp": timestamp,
            "command": command,
            "session": active_session_name(),
            "before_exists": before_text is not None,
            "before_snapshot_path": snapshot_name if before_text is not None else None,
            "before_fingerprint": _fingerprint_text(before_text),
            "after_fingerprint": _fingerprint_text(after_text),
        }
    )
    snapshots = {snapshot_name: before_text} if before_text is not None else {}
    _commit_journal(connection, table, live_text=after_text, records=records, snapshots=snapshots)


def _journal_path(connection: str, table: str) -> Path:
    return get_metadata_dir(connection) / ".journals" / f"{table}.json"


def _commit_journal(
    connection: str,
    table: str,
    *,
    live_text: str | None,
    records: list[dict],
    snapshots: dict[str, str],
) -> None:
    journal = _journal_path(connection, table)
    _write_text_atomic(
        journal,
        json.dumps({"live_text": live_text, "records": records, "snapshots": snapshots}),
    )
    _recover_journal(connection, table)


def _recover_journal(connection: str, table: str) -> None:
    journal = _journal_path(connection, table)
    if not journal.exists():
        return
    payload = json.loads(journal.read_text(encoding="utf-8"))
    history_dir = metadata_history_dir(connection, table)
    for name, text in payload["snapshots"].items():
        _write_text_atomic(history_dir / name, text)
    path = metadata_path(connection, table)
    if payload["live_text"] is None:
        with suppress(FileNotFoundError):
            path.unlink()
    else:
        _write_text_atomic(path, payload["live_text"])
    _write_history_records(connection, table, payload["records"])
    journal.unlink()


def _fingerprint_text(text: str | None) -> str | None:
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
