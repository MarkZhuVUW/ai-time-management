"""External acceptance must never interrupt an existing customer gateway."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"))
import external_server
class ExternalAcceptanceGuards(unittest.TestCase):
    def test_missing_or_foreign_cleanup_lease_performs_no_gateway_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            lease=Path(directory)/"lease"
            with patch.object(external_server,"LEASE",lease),patch.object(external_server,"run") as command:
                external_server.cleanup("a"*40,"b"*32);command.assert_not_called()
                lease.write_text(json.dumps({"revision":"a"*40,"lease":"c"*32}))
                with self.assertRaises(RuntimeError):external_server.cleanup("a"*40,"b"*32)
                command.assert_not_called()
    def test_existing_customer_stops_cleanup_before_any_service_or_peer_change(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory);lease=p/"lease";database=p/"db.sqlite3"
            lease.write_text(json.dumps({"revision":"a"*40,"lease":"b"*32}))
            with sqlite3.connect(database) as c:c.execute("CREATE TABLE users(id TEXT)");c.execute("INSERT INTO users VALUES('actual-customer')")
            with patch.object(external_server,"LEASE",lease),patch.object(external_server,"MAIN_DB",database),patch.object(external_server,"run") as command:
                with self.assertRaises(RuntimeError):external_server.cleanup("a"*40,"b"*32)
                command.assert_not_called();self.assertTrue(lease.exists())
if __name__=="__main__":unittest.main()
