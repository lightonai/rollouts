from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from rollouts.appworld.sqlite_state import (
    ArtifactByteLimitExceeded,
    NativeStateError,
    assert_database_file_integrity,
    assert_database_integrity,
    capture_content_addressed_snapshot,
    load_world_from_snapshot,
    logical_world_delta,
    normalize_database,
    normalize_world,
)


def make_database(path: Path, *, with_fts: bool = False, broken_fk: bool = False) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        connection.execute(
            "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER, value TEXT, "
            "FOREIGN KEY(parent_id) REFERENCES parent(id))"
        )
        connection.execute("INSERT INTO parent(id, name) VALUES (1, 'before')")
        connection.execute(
            "INSERT INTO child(id, parent_id, value) VALUES (?, ?, ?)",
            (1, 99 if broken_fk else 1, "child"),
        )
        if with_fts:
            connection.execute("CREATE VIRTUAL TABLE notes_fts USING fts5(text)")
            connection.execute("INSERT INTO notes_fts(text) VALUES ('searchable')")
        connection.commit()
    finally:
        connection.close()


def make_large_integer_database(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE values_ (id INTEGER PRIMARY KEY, value INTEGER)")
        connection.execute(
            "INSERT INTO values_(id, value) VALUES (?, ?)",
            (1, (1 << 63) - 1),
        )
        connection.commit()
    finally:
        connection.close()


class SQLiteNormalizationTests(unittest.TestCase):
    def test_full_width_sqlite_integer_is_native_hashable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "wide.db"
            make_large_integer_database(database)
            world = normalize_world(Path(temporary), expected_databases=1)
            row = world["databases"]["wide"]["tables"]["values_"]["rows"][0]
            self.assertEqual(row["value"], (1 << 63) - 1)
            self.assertRegex(world["world_sha256"], r"^[0-9a-f]{64}$")

    def test_fts_shadows_are_excluded_and_logical_projection_is_not_a_delta(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "app.db"
            make_database(database, with_fts=True)
            before = normalize_world(Path(temporary), expected_databases=1)
            normalized = before["databases"]["app"]
            self.assertIn("notes_fts", normalized["tables"])
            self.assertTrue(normalized["tables"]["notes_fts"]["logical_fts_projection"])
            self.assertTrue(normalized["physical_fts_excluded"])
            self.assertFalse(
                set(normalized["physical_fts_excluded"]) & set(normalized["tables"])
            )

            connection = sqlite3.connect(database)
            connection.execute("UPDATE parent SET name='after' WHERE id=1")
            connection.execute("INSERT INTO notes_fts(text) VALUES ('history only')")
            connection.commit()
            connection.close()
            after = normalize_world(Path(temporary), expected_databases=1)
            delta = logical_world_delta(before, after)
            self.assertEqual([(item["table"], item["kind"]) for item in delta], [("parent", "update")])
            self.assertEqual(delta[0]["changed_fields"], {"name": {"before": "before", "after": "after"}})

    def test_integrity_and_cardinality_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_database(root / "broken-fk.db", broken_fk=True)
            normalized = normalize_database(root / "broken-fk.db")
            with self.assertRaises(NativeStateError):
                assert_database_file_integrity(root / "broken-fk.db")
            assert_database_integrity(normalized)
            with self.assertRaises(NativeStateError):
                normalize_world(root, expected_databases=12)

            corrupt = root / "corrupt.db"
            corrupt.write_bytes(b"not a sqlite database")
            with self.assertRaises(NativeStateError):
                normalize_database(corrupt)

    def test_content_addressed_snapshot_round_trip_and_path_escape(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            db_home = root / "dbs"
            artifact = root / "artifact"
            db_home.mkdir()
            make_database(db_home / "alpha.db", with_fts=True)
            make_database(db_home / "beta.db")

            snapshot = capture_content_addressed_snapshot(
                db_home,
                artifact,
                Path("candidate-001") / "initial",
                expected_databases=2,
            )
            world = load_world_from_snapshot(artifact, snapshot, expected_databases=2)
            self.assertEqual(world["world_sha256"], snapshot["world_sha256"])
            self.assertEqual(len(list((artifact / "native" / "appworld" / "blobs").glob("*.db"))), 2)
            self.assertEqual(len(list((artifact / "native" / "appworld" / "normalized").glob("*.json"))), 2)
            self.assertTrue((artifact / snapshot["snapshot_ref"]).is_file())

            escaped = copy.deepcopy(snapshot)
            first = sorted(escaped["databases"])[0]
            escaped["databases"][first]["normalized_ref"] = "../outside.json"
            with self.assertRaises(NativeStateError):
                load_world_from_snapshot(artifact, escaped)

            with self.assertRaises(NativeStateError):
                capture_content_addressed_snapshot(
                    db_home, artifact, Path("../escape"), expected_databases=2
                )

            first_record = snapshot["databases"][sorted(snapshot["databases"])[0]]
            (artifact / first_record["blob_ref"]).write_bytes(b"tampered")
            with self.assertRaisesRegex(NativeStateError, "blob hash mismatch"):
                load_world_from_snapshot(artifact, snapshot)

            # The on-disk snapshot is canonical compact JSON, not pretty or newline-mutated.
            raw = (artifact / snapshot["snapshot_ref"]).read_text(encoding="utf-8")
            self.assertEqual(json.loads(raw)["database_count"], 2)
            self.assertFalse(raw.endswith("\n"))

    def test_snapshot_byte_ceiling_fails_before_retaining_blobs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            db_home = root / "dbs"
            artifact = root / "artifact"
            db_home.mkdir()
            make_database(db_home / "alpha.db")

            with self.assertRaises(ArtifactByteLimitExceeded):
                capture_content_addressed_snapshot(
                    db_home,
                    artifact,
                    Path("candidate-001") / "initial",
                    expected_databases=1,
                    byte_ceiling=1,
                )

            blobs = artifact / "native" / "appworld" / "blobs"
            self.assertEqual(list(blobs.glob("*.db")), [])


if __name__ == "__main__":
    unittest.main()
