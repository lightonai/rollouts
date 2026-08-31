"""Logical SQLite state, deltas, and content-addressed evidence.

This module retains the state mechanics used by the AppWorld experiments.
The failed ordering executor and its semantic machinery are not included.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .canonical import (
    native_canonical_dumps,
    native_json_value,
    native_object_sha256,
    sha256_bytes,
    sha256_file,
)
from .ownership import OwnershipError, resolved_descendant


class NativeStateError(RuntimeError):
    """Raised when native state cannot be captured or verified exactly."""


class ArtifactByteLimitExceeded(NativeStateError):
    """Raised before committing evidence beyond the physical byte ceiling."""


_FTS_SHADOW_SUFFIXES = (
    "_data",
    "_idx",
    "_content",
    "_docsize",
    "_config",
    "_segments",
    "_segdir",
    "_stat",
)


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def is_logical_fts_table(create_sql: str | None) -> bool:
    return bool(
        create_sql
        and "virtual table" in create_sql.lower()
        and "using fts" in create_sql.lower()
    )


def is_physical_fts_table(name: str, logical_fts_tables: Sequence[str]) -> bool:
    return any(name == logical + suffix for logical in logical_fts_tables for suffix in _FTS_SHADOW_SUFFIXES)


def _readonly_connection(path: Path) -> sqlite3.Connection:
    resolved = path.resolve(strict=True)
    return sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True)


def normalize_database(path: Path) -> dict[str, Any]:
    """Capture every ordinary/logical table deterministically and read-only."""

    try:
        connection = _readonly_connection(path)
        try:
            integrity_values = [
                str(row[0]) for row in connection.execute("PRAGMA integrity_check").fetchall()
            ]
            definitions = connection.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            logical_fts = tuple(
                name for name, create_sql in definitions if is_logical_fts_table(create_sql)
            )
            tables: dict[str, Any] = {}
            physical_fts: list[str] = []
            for table_name, create_sql in definitions:
                if is_physical_fts_table(table_name, logical_fts):
                    physical_fts.append(table_name)
                    continue
                table_info = connection.execute(
                    f"PRAGMA table_info({quote_identifier(table_name)})"
                ).fetchall()
                columns = [str(row[1]) for row in table_info]
                primary_key = [
                    str(row[1])
                    for row in sorted(table_info, key=lambda item: item[5])
                    if row[5]
                ]
                foreign_keys = [
                    {
                        "from": str(row[3]),
                        "target_table": str(row[2]),
                        "target_column": str(row[4]),
                    }
                    for row in connection.execute(
                        f"PRAGMA foreign_key_list({quote_identifier(table_name)})"
                    ).fetchall()
                ]
                raw_rows = connection.execute(
                    f"SELECT * FROM {quote_identifier(table_name)}"
                ).fetchall()
                normalized_rows = [
                    dict(
                        zip(
                            columns,
                            [native_json_value(value) for value in raw],
                            strict=True,
                        )
                    )
                    for raw in raw_rows
                ]
                normalized_rows.sort(key=native_canonical_dumps)
                tables[table_name] = {
                    "columns": columns,
                    "primary_key": primary_key,
                    "foreign_keys": sorted(foreign_keys, key=native_canonical_dumps),
                    "logical_fts_projection": table_name in logical_fts,
                    "rows": normalized_rows,
                }
            return {
                "database": path.name,
                "integrity_check": integrity_values,
                "physical_fts_excluded": sorted(physical_fts),
                "tables": tables,
            }
        finally:
            connection.close()
    except (OSError, sqlite3.DatabaseError) as error:
        raise NativeStateError(f"failed to normalize SQLite database: {path.name}") from error


def assert_database_integrity(database: Mapping[str, Any]) -> None:
    if database.get("integrity_check") != ["ok"]:
        raise NativeStateError(
            f"SQLite integrity failed for {database.get('database', '<unknown>')}"
        )


def assert_database_file_integrity(path: Path) -> None:
    """Fail closed on both physical SQLite and declared-FK corruption.

    Foreign-key results are deliberately not embedded in normalized state:
    they were absent from the archived projection that defines the frozen
    base-world hash.
    """

    try:
        connection = _readonly_connection(path)
        try:
            integrity = [
                str(row[0]) for row in connection.execute("PRAGMA integrity_check").fetchall()
            ]
            foreign_key_failures = connection.execute("PRAGMA foreign_key_check").fetchall()
        finally:
            connection.close()
    except (OSError, sqlite3.DatabaseError) as error:
        raise NativeStateError(f"failed to inspect SQLite database: {path.name}") from error
    if integrity != ["ok"]:
        raise NativeStateError(f"SQLite integrity failed for {path.name}")
    if foreign_key_failures:
        raise NativeStateError(
            f"SQLite foreign-key check failed for {path.name}"
        )


def normalize_world(db_home: Path, *, expected_databases: int | None = None) -> dict[str, Any]:
    paths = sorted(db_home.glob("*.db"))
    if expected_databases is not None and len(paths) != expected_databases:
        raise NativeStateError(
            f"expected {expected_databases} databases, found {len(paths)}"
        )
    databases = {path.stem: normalize_database(path) for path in paths}
    world = {"databases": databases}
    world["world_sha256"] = native_object_sha256(databases)
    return world


def sqlite_backup(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_connection = _readonly_connection(source)
    destination_connection = sqlite3.connect(destination)
    try:
        source_connection.backup(destination_connection)
    finally:
        destination_connection.close()
        source_connection.close()


def _row_counter(table: Mapping[str, Any] | None) -> Counter[str]:
    return Counter(native_canonical_dumps(row) for row in (table or {}).get("rows", []))


def _index_by_key(table: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    key_fields = table.get("primary_key", [])
    if not key_fields:
        return {}
    output: dict[str, Mapping[str, Any]] = {}
    for row in table.get("rows", []):
        key = native_canonical_dumps([row.get(field) for field in key_fields])
        if key in output:
            return {}
        output[key] = row
    return output


def logical_world_delta(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Return ordinary logical row changes, excluding logical/physical FTS history."""

    changes: list[dict[str, Any]] = []
    before_dbs, after_dbs = before["databases"], after["databases"]
    for database in sorted(set(before_dbs) | set(after_dbs)):
        before_tables = before_dbs.get(database, {}).get("tables", {})
        after_tables = after_dbs.get(database, {}).get("tables", {})
        for table_name in sorted(set(before_tables) | set(after_tables)):
            before_table = before_tables.get(
                table_name, {"rows": [], "primary_key": []}
            )
            after_table = after_tables.get(
                table_name, {"rows": [], "primary_key": []}
            )
            if before_table.get("logical_fts_projection") or after_table.get(
                "logical_fts_projection"
            ):
                continue

            before_index = _index_by_key(before_table)
            after_index = _index_by_key(after_table)
            handled_before: set[str] = set()
            handled_after: set[str] = set()
            if before_index and after_index:
                for key in sorted(set(before_index) & set(after_index)):
                    old, new = before_index[key], after_index[key]
                    handled_before.add(native_canonical_dumps(old))
                    handled_after.add(native_canonical_dumps(new))
                    if old != new:
                        changed_fields = {
                            field: {"before": old.get(field), "after": new.get(field)}
                            for field in sorted(set(old) | set(new))
                            if old.get(field) != new.get(field)
                        }
                        changes.append(
                            {
                                "kind": "update",
                                "database": database,
                                "table": table_name,
                                "primary_key": after_table.get("primary_key", []),
                                "foreign_keys": after_table.get("foreign_keys", []),
                                "key": json.loads(key),
                                "before": old,
                                "after": new,
                                "changed_fields": changed_fields,
                            }
                        )

            before_counter = _row_counter(before_table)
            after_counter = _row_counter(after_table)
            for raw in handled_before:
                before_counter[raw] -= 1
            for raw in handled_after:
                after_counter[raw] -= 1
            for raw in sorted((after_counter - before_counter).elements()):
                changes.append(
                    {
                        "kind": "add",
                        "database": database,
                        "table": table_name,
                        "primary_key": after_table.get("primary_key", []),
                        "foreign_keys": after_table.get("foreign_keys", []),
                        "row": json.loads(raw),
                    }
                )
            for raw in sorted((before_counter - after_counter).elements()):
                changes.append(
                    {
                        "kind": "remove",
                        "database": database,
                        "table": table_name,
                        "primary_key": before_table.get("primary_key", []),
                        "foreign_keys": before_table.get("foreign_keys", []),
                        "row": json.loads(raw),
                    }
                )
    return changes


def _artifact_bytes(root: Path, *, exclude: Path | None = None) -> int:
    return sum(
        path.stat().st_size
        for path in root.rglob("*")
        if path.is_file() and (exclude is None or path != exclude)
    )


def capture_content_addressed_snapshot(
    db_home: Path,
    artifact_root: Path,
    snapshot_relative_id: Path,
    *,
    expected_databases: int = 12,
    byte_ceiling: int | None = None,
) -> dict[str, Any]:
    """Capture one reconstructible native snapshot beneath the artifact root."""

    artifact_root.mkdir(parents=True, exist_ok=True)
    artifact_root = artifact_root.resolve(strict=True)
    native_root = artifact_root / "native" / "appworld"
    blob_root = native_root / "blobs"
    normalized_root = native_root / "normalized"
    snapshot_root = native_root / "snapshots"
    for directory in (blob_root, normalized_root, snapshot_root):
        directory.mkdir(parents=True, exist_ok=True)

    try:
        snapshot_directory = resolved_descendant(
            snapshot_root / snapshot_relative_id, snapshot_root, must_exist=False
        )
    except OwnershipError as error:
        raise NativeStateError("snapshot relative id escapes the snapshot root") from error
    if snapshot_directory.exists():
        raise NativeStateError("snapshot relative id already exists")

    db_paths = sorted(db_home.glob("*.db"))
    if len(db_paths) != expected_databases:
        raise NativeStateError(
            f"expected {expected_databases} databases, found {len(db_paths)}"
        )

    database_records: dict[str, Any] = {}
    normalized_databases: dict[str, Any] = {}
    for source in db_paths:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix="snapshot-", suffix=".db", dir=blob_root
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            sqlite_backup(source, temporary)
            digest = sha256_file(temporary)
            blob = blob_root / f"{digest}.db"
            if blob.exists():
                if sha256_file(blob) != digest:
                    raise NativeStateError("content-address collision")
            else:
                if byte_ceiling is not None:
                    proposed = _artifact_bytes(artifact_root, exclude=temporary) + temporary.stat().st_size
                    if proposed > byte_ceiling:
                        raise ArtifactByteLimitExceeded(
                            f"snapshot blob would exceed {byte_ceiling} bytes"
                        )
                temporary.replace(blob)

            normalized = normalize_database(blob)
            normalized["database"] = source.name
            assert_database_integrity(normalized)
            assert_database_file_integrity(blob)
            normalized_bytes = native_canonical_dumps(normalized).encode("utf-8")
            normalized_digest = sha256_bytes(normalized_bytes)
            normalized_path = normalized_root / f"{normalized_digest}.json"
            if normalized_path.exists():
                if sha256_file(normalized_path) != normalized_digest:
                    raise NativeStateError("normalized content-address collision")
            else:
                normalized_path.write_bytes(normalized_bytes)

            database_records[source.name] = {
                "blob_ref": blob.relative_to(artifact_root).as_posix(),
                "blob_sha256": digest,
                "bytes": blob.stat().st_size,
                "normalized_ref": normalized_path.relative_to(artifact_root).as_posix(),
                "normalized_sha256": normalized_digest,
                "integrity_check": normalized["integrity_check"],
            }
            normalized_databases[source.stem] = normalized
        finally:
            if temporary.exists():
                temporary.unlink()

    snapshot_directory.mkdir(parents=True, exist_ok=False)
    snapshot_path = snapshot_directory / "snapshot.json"
    snapshot_record = {
        "database_count": len(database_records),
        "databases": database_records,
        "world_sha256": native_object_sha256(normalized_databases),
    }
    snapshot_path.write_bytes(native_canonical_dumps(snapshot_record).encode("utf-8"))
    return {
        **snapshot_record,
        "snapshot_ref": snapshot_path.relative_to(artifact_root).as_posix(),
        "snapshot_sha256": sha256_file(snapshot_path),
    }


def load_world_from_snapshot(
    artifact_root: Path,
    snapshot: Mapping[str, Any],
    *,
    expected_databases: int | None = None,
) -> dict[str, Any]:
    """Load and hash normalized evidence without trusting stored references."""

    from .artifact_refs import resolve_artifact_reference

    records = snapshot.get("databases")
    if not isinstance(records, Mapping):
        raise NativeStateError("snapshot databases must be an object")
    declared_count = snapshot.get("database_count")
    if declared_count != len(records):
        raise NativeStateError("snapshot database count does not match records")
    if expected_databases is not None and declared_count != expected_databases:
        raise NativeStateError(
            f"expected {expected_databases} snapshot databases, found {declared_count}"
        )

    databases: dict[str, Any] = {}
    for filename, record in sorted(records.items()):
        if not isinstance(filename, str) or Path(filename).name != filename or not filename.endswith(".db"):
            raise NativeStateError("snapshot database name is not a plain .db filename")
        if not isinstance(record, Mapping):
            raise NativeStateError("snapshot database record must be an object")
        try:
            blob_path = resolve_artifact_reference(artifact_root, record["blob_ref"])
            normalized_path = resolve_artifact_reference(
                artifact_root, record["normalized_ref"]
            )
        except (KeyError, TypeError, ValueError) as error:
            raise NativeStateError("snapshot content reference is invalid") from error
        if sha256_file(blob_path) != record.get("blob_sha256"):
            raise NativeStateError("snapshot database blob hash mismatch")
        if blob_path.stat().st_size != record.get("bytes"):
            raise NativeStateError("snapshot database blob size mismatch")
        assert_database_file_integrity(blob_path)
        if sha256_file(normalized_path) != record.get("normalized_sha256"):
            raise NativeStateError("normalized evidence hash mismatch")
        try:
            normalized = json.loads(normalized_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise NativeStateError("normalized evidence is not valid JSON") from error
        if normalized.get("database") != filename:
            raise NativeStateError("normalized database identity mismatch")
        assert_database_integrity(normalized)
        stem = Path(filename).stem
        if stem in databases:
            raise NativeStateError("duplicate normalized database stem")
        databases[stem] = normalized

    world = {"databases": databases, "world_sha256": native_object_sha256(databases)}
    if world["world_sha256"] != snapshot.get("world_sha256"):
        raise NativeStateError("snapshot world hash mismatch")
    return world
