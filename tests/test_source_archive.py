"""Synthetic private chat archive roundtrips, integrity and path boundaries."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

from audit.source_archive import build, restore


@contextmanager
def workspace():
    old = Path.cwd()
    with tempfile.TemporaryDirectory() as temporary:
        os.chdir(temporary)
        Path("private/raw").mkdir(parents=True)
        try:
            yield
        finally:
            os.chdir(old)


class SourceArchiveTests(unittest.TestCase):
    def source(self, entries=None):
        path = Path("private/raw/original.zip")
        rows = entries or {"conversations-000.json": b'[ {"text": "hello"} ]\n',
                           "conversations-001.json": ' ["中文", 123]\n'.encode(),
                           "user.json": b'{"private-account":"excluded"}',
                           "asset.dat": b'not-chat-data'}
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in rows.items():
                archive.writestr(name, data)
        return path, rows

    def test_exact_member_roundtrip_and_shard_reassembly(self):
        with workspace():
            source, entries = self.source()
            original = source.read_bytes()
            manifest = build(source, Path("private/compact"), split_bytes=75)
            self.assertGreater(len(manifest["parts"]), 1)
            self.assertTrue(all(row["bytes"] <= 75 for row in manifest["parts"]))
            self.assertEqual([row["name"] for row in manifest["selected_members"]],
                             ["conversations-000.json", "conversations-001.json"])
            # Restore must use the parts, not depend on the redundant combined ZIP.
            Path("private/compact/source-chat.zip").unlink()
            result = restore(Path("private/compact/source-chat-manifest.json"), Path("private/restored"))
            self.assertEqual(result["restored_members"], 2)
            for name in ("conversations-000.json", "conversations-001.json"):
                self.assertEqual(Path("private/restored", name).read_bytes(), entries[name])
            self.assertEqual(sorted(x.name for x in Path("private/restored").iterdir()),
                             ["conversations-000.json", "conversations-001.json"])
            self.assertEqual(source.read_bytes(), original)
            with self.assertRaises(ValueError):
                build(source, Path("private/compact"))
            with self.assertRaises(ValueError):
                restore(Path("private/compact/source-chat-manifest.json"), Path("private/restored"))

    def test_tampered_shard_fails_without_creating_restore_target(self):
        with workspace():
            source, _ = self.source()
            manifest = build(source, Path("private/compact"), split_bytes=75)
            part = Path("private/compact", manifest["parts"][0]["name"])
            data = bytearray(part.read_bytes()); data[0] ^= 1; part.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "hash or size mismatch"):
                restore(Path("private/compact/source-chat-manifest.json"), Path("private/restored"))
            self.assertFalse(Path("private/restored").exists())

    def test_unsafe_source_member_is_rejected(self):
        with workspace():
            source, _ = self.source({"../conversations-000.json": b'[]'})
            with self.assertRaises(ValueError):
                build(source, Path("private/compact"))
            self.assertFalse(Path("conversations-000.json").exists())
            self.assertEqual(list(Path("private/compact").iterdir()), [])

    def test_manifest_traversal_and_output_escape_are_rejected(self):
        with workspace():
            source, _ = self.source()
            with self.assertRaises(ValueError):
                build(source, Path("public"))
            build(source, Path("private/compact"))
            path = Path("private/compact/source-chat-manifest.json")
            manifest = json.loads(path.read_text())
            manifest["parts"][0]["name"] = "../original.zip"
            path.write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                restore(path, Path("private/restored"))
            self.assertFalse(Path("private/restored").exists())

    def test_wrong_combined_and_member_hash_are_rejected(self):
        with workspace():
            source, _ = self.source()
            build(source, Path("private/compact"))
            path = Path("private/compact/source-chat-manifest.json")
            manifest = json.loads(path.read_text())
            original_chat_zip = dict(manifest["chat_zip"])
            manifest["chat_zip"]["sha256"] = "0" * 64
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "Combined archive"):
                restore(path, Path("private/restored"))
            manifest["chat_zip"] = original_chat_zip
            manifest["selected_members"][0]["sha256"] = "0" * 64
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "Member hash"):
                restore(path, Path("private/restored"))
            self.assertFalse(Path("private/restored").exists())


if __name__ == "__main__":
    unittest.main()
