"""Regression tests for private, non-redirected schema migration backups."""

import os
import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from addarr.store import SCHEMA, Store


class SchemaBackupPathTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / "config"
        with closing(Store(self.directory)) as store:
            store.set_setting("language", "es-es")
            store.execute("INSERT INTO downloads(instance,nzo_id,percent) VALUES('qb','hash',42)")
            store.db.executescript(
                "DROP TABLE telegram_cards;"
                "ALTER TABLE downloads DROP COLUMN total_mb;"
                "ALTER TABLE downloads DROP COLUMN speed_mb;"
                "PRAGMA user_version=4;"
            )

    def assert_version(self, expected):
        with closing(sqlite3.connect(self.directory / "addarr.db")) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], expected)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT percent FROM downloads").fetchone()[0], 42)

    def test_backup_reserved_before_sqlite_copy_and_keeps_old_schema(self):
        original_backup = Store.backup

        def inspect_destination(store, destination):
            self.assertTrue(destination.is_file())
            self.assertEqual(destination.parent, self.directory.resolve() / "backups")
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
            original_backup(store, destination)

        with patch.object(Store, "backup", autospec=True, side_effect=inspect_destination):
            with closing(Store(self.directory)) as store:
                self.assertEqual(store.setting("language"), "es-es")
        self.assert_version(5)
        backup, = (self.directory / "backups").glob("before-schema-v5-*.db")
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT percent FROM downloads").fetchone()[0], 42)

    @unittest.skipIf(os.name == "nt", "Creating symlinks may require Windows privileges")
    def test_redirected_backup_folder_rejected_before_migration(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.directory / "backups").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "Schema backup directory"):
            Store(self.directory)
        self.assertEqual(list(outside.iterdir()), [])
        self.assert_version(4)

    def test_existing_backup_is_preserved(self):
        backups = self.directory / "backups"
        backups.mkdir()
        previous = backups / "before-schema-v5-previous.db"
        previous.write_bytes(b"existing backup")
        with closing(Store(self.directory)):
            pass
        self.assert_version(5)
        self.assertEqual(previous.read_bytes(), b"existing backup")
        self.assertEqual(len(list(backups.glob("before-schema-v5-*.db"))), 2)

    def test_failed_backup_is_removed_and_schema_stays_unchanged(self):
        def interrupted_copy(store, destination):
            destination.write_bytes(b"partial")
            raise OSError("interrupted backup")

        with patch.object(Store, "backup", autospec=True, side_effect=interrupted_copy):
            with self.assertRaisesRegex(OSError, "interrupted backup"):
                Store(self.directory)
        self.assert_version(4)
        self.assertEqual(list((self.directory / "backups").iterdir()), [])
        with closing(Store(self.directory)):
            pass
        self.assert_version(5)

    def test_earlier_schema_migrations_keep_the_original_snapshot(self):
        for version in (1, 2, 3):
            with self.subTest(version=version):
                directory = self.root / f"version-{version}"
                directory.mkdir()
                with closing(sqlite3.connect(directory / "addarr.db")) as db:
                    db.executescript(SCHEMA)
                    if version >= 2:
                        db.executescript(
                            "ALTER TABLE requests ADD COLUMN chat_id INTEGER;"
                            "ALTER TABLE requests ADD COLUMN thread_id INTEGER;"
                            "ALTER TABLE outbox ADD COLUMN thread_id INTEGER;"
                        )
                    if version >= 3:
                        db.execute("ALTER TABLE requests ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
                    db.execute(f"PRAGMA user_version={version}")  # Fixed test fixture versions.
                    db.execute("INSERT INTO settings VALUES('language', '\"es-es\"')")
                    db.commit()
                with closing(Store(directory)) as store:
                    self.assertEqual(store.setting("language"), "es-es")
                    self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], 5)
                    self.assertEqual(store.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                backup, = (directory / "backups").glob(f"before-schema-v{version + 1}-*.db")
                with closing(sqlite3.connect(backup)) as db:
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    @unittest.skipIf(os.name == "nt", "Creating symlinks may require Windows privileges")
    def test_operator_selected_data_directory_alias_is_allowed(self):
        alias = self.root / "configured-alias"
        alias.symlink_to(self.directory, target_is_directory=True)
        with closing(Store(alias)) as store:
            self.assertEqual(store.setting("language"), "es-es")
        self.assert_version(5)
        self.assertEqual(len(list((self.directory / "backups").glob("before-schema-v5-*.db"))), 1)


if __name__ == "__main__":
    unittest.main()
