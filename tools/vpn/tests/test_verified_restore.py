"""Regression tests for authenticated standalone SQLite restoration."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from control.backup import REQUIRED, copy_db, digest


class VerifiedRestoreTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.db = self.root / "live.sqlite"
        with closing(sqlite3.connect(self.db)) as conn:
            for name in sorted(REQUIRED | {"account_codes", "passwords"}):
                conn.execute(f"CREATE TABLE {name} (value TEXT)")
                conn.execute(f"INSERT INTO {name} VALUES ('original')")
            conn.commit()
        self.db.chmod(0o600)
        self.backup = self.root / "backup.sqlite"
        self.sha = copy_db(self.db, self.backup)["sha256"]
        self.dest = self.root / "restored.sqlite"

    def test_restore_verified_snapshot_and_revoke_credentials(self):
        result = copy_db(self.backup, self.dest, self.sha, restore=True)
        self.assertTrue(result["customer_tokens_invalidated"])
        self.assertFalse(result["deployed"])
        with closing(sqlite3.connect(self.dest)) as conn:
            self.assertEqual(conn.execute("SELECT value FROM users").fetchall(), [("original",)])
            for table in ("customer_tokens", "account_codes", "passwords"):
                self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_missing_wrong_and_malformed_digest(self):
        for checksum in (None, "", "a"*64, "not-a-digest"):
            with self.subTest(checksum=checksum):
                with self.assertRaises(ValueError):
                    copy_db(self.backup, self.dest, checksum, restore=True)
                self.assertFalse(self.dest.exists())

    def test_source_and_destination_sidecars_rejected(self):
        for base in (self.backup, self.dest):
            for suffix in ("-wal", "-shm", "-journal"):
                with self.subTest(base=base.name, suffix=suffix):
                    sidecar = Path(str(base)+suffix)
                    sidecar.symlink_to(self.root/"missing")
                    try:
                        with self.assertRaises(ValueError):
                            copy_db(self.backup, self.dest, self.sha, restore=True)
                        self.assertFalse(self.dest.exists())
                    finally:
                        sidecar.unlink()

    def test_live_wal_not_accepted_as_restore_artifact(self):
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            conn.execute("INSERT INTO users VALUES ('uncheckpointed')")
            conn.commit()
            with self.assertRaises(ValueError):
                copy_db(self.db, self.dest, digest(self.db), restore=True)
            # Backup remains supported for a live source with committed WAL data.
            new_backup = self.root / "wal-backup.sqlite"
            sha = copy_db(self.db, new_backup)["sha256"]
            copy_db(new_backup, self.dest, sha, restore=True)
        with closing(sqlite3.connect(self.dest)) as restored:
            self.assertEqual(restored.execute("SELECT count(*) FROM users").fetchone()[0], 2)

    def test_wal_header_without_sidecars_rejected(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
        self.assertFalse(Path(str(self.db)+"-wal").exists())
        with self.assertRaises(ValueError):
            copy_db(self.db, self.dest, digest(self.db), restore=True)
        self.assertFalse(self.dest.exists())
