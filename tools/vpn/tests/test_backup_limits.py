"""Backup limits and cleanup regressions."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from control import backup
from control.store import Store


class TestBackupLimits(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.source=self.root/"source.sqlite3"
        Store(self.source)
        self.source.chmod(0o600)
        self.destination=self.root/"backup.sqlite3"

    def test_progress_deadline_and_size(self):
        clock=[10.0]
        check=backup.backup_progress(20.0,4096,clock=lambda:clock[0])
        check(sqlite3.SQLITE_OK,1,2)
        with patch.object(backup,"MAX_BYTES",4096):
            with self.assertRaises(ValueError):
                check(sqlite3.SQLITE_OK,1,2)
        clock[0]=20.0
        with self.assertRaises(TimeoutError):
            check(sqlite3.SQLITE_BUSY,1,2)

    def test_deadline_does_not_publish_or_leave_temporary_database(self):
        with patch.object(backup,"BACKUP_SECONDS",0):
            with self.assertRaises((TimeoutError,sqlite3.Error)):
                backup.copy_db(self.source,self.destination)
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.root.glob(".vpn-db-*")),[])
        self.assertTrue(self.source.exists())

    def test_normal_backup_still_validates(self):
        result=backup.copy_db(self.source,self.destination)
        self.assertEqual(result["sha256"],backup.digest(self.destination))
        self.assertFalse(result["deployed"])
        self.assertEqual(self.destination.stat().st_mode & 0o077,0)
