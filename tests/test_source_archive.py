"""Synthetic private chat archive roundtrips, integrity and path boundaries."""

from contextlib import contextmanager, redirect_stdout
import io
import json
import os
import runpy
from pathlib import Path
import tempfile
from unittest.mock import patch
import warnings
import unittest
import zipfile

from audit.source_archive import build, main, restore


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



    def test_build_validates_shard_size_input_and_output_before_writes(self):
        with workspace():
            source, _ = self.source()
            original = source.read_bytes()
            for candidate, output, size in (
                (source, Path("private/new"), 0),
                (Path("private/raw/missing.zip"), Path("private/new"), 1),
                (source, source, 1),
                (source, source.parent, 1),
            ):
                with self.subTest(candidate=candidate, output=output, size=size):
                    with self.assertRaises(ValueError):
                        build(candidate, output, size)
                    self.assertEqual(source.read_bytes(), original)
            self.assertFalse(Path("private/new").exists())

    def test_nested_duplicate_and_empty_chat_exports_are_rejected(self):
        with workspace():
            for entries in (
                [("nested/conversations-000.json", b"[]")],
                [("conversations-000.json", b"[]"), ("conversations-000.json", b"[1]")],
                [("metadata.json", b"{}")],
            ):
                with self.subTest(entries=entries):
                    source = Path("private/raw/original.zip")
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", UserWarning)
                        with zipfile.ZipFile(source, "w") as archive:
                            for name, body in entries:
                                archive.writestr(name, body)
                    with self.assertRaises(ValueError):
                        build(source, Path("private/compact"))
                    self.assertEqual(list(Path("private/compact").iterdir()), [])

    def test_manifest_schema_and_member_set_are_checked_before_restore(self):
        with workspace():
            source, _ = self.source()
            original = build(source, Path("private/compact"))
            path = Path("private/compact/source-chat-manifest.json")
            for mutation, reason in (
                ({"schema_version": 2}, "Invalid chat backup manifest"),
                ({"parts": []}, "Invalid chat backup manifest"),
                ({"selected_members": []}, "Invalid chat backup manifest"),
                ({"selected_members": original["selected_members"] * 2}, "Duplicate members"),
                ({"selected_members": original["selected_members"][:1]}, "Archive does not match"),
            ):
                with self.subTest(mutation=mutation):
                    path.write_text(json.dumps(dict(original, **mutation)))
                    with self.assertRaisesRegex(ValueError, reason):
                        restore(path, Path("private/restored"))
                    self.assertFalse(Path("private/restored").exists())

    def test_restore_refuses_target_containing_backup_and_symlink_escape(self):
        with workspace():
            source, _ = self.source()
            build(source, Path("private/compact"))
            path = Path("private/compact/source-chat-manifest.json")
            before = {p.name: p.read_bytes() for p in path.parent.iterdir()}
            with self.assertRaisesRegex(ValueError, "must not contain backup"):
                restore(path, path.parent)
            Path("outside").mkdir()
            Path("private/escape").symlink_to(Path("outside").resolve(), target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "without symlink escape"):
                restore(path, Path("private/escape"))
            self.assertEqual(list(Path("outside").iterdir()), [])
            self.assertEqual({p.name: p.read_bytes() for p in path.parent.iterdir()}, before)

    def test_cli_build_and_restore_report_only_aggregate_metadata(self):
        with workspace():
            source, entries = self.source()
            capture = io.StringIO()
            with patch("sys.argv", ["source_archive", "build", str(source), "--out",
                                     "private/compact", "--split-bytes", "75"]), redirect_stdout(capture):
                main()
            report = json.loads(capture.getvalue())
            self.assertEqual(report["chat_json_members"], 2)
            self.assertGreater(report["shards"], 1)
            self.assertEqual(set(report), {"chat_json_members", "chat_zip_bytes", "shards", "scope"})
            capture = io.StringIO()
            with patch("sys.argv", ["source_archive", "restore",
                                     "private/compact/source-chat-manifest.json", "--out",
                                     "private/restored"]), redirect_stdout(capture):
                main()
            self.assertEqual(json.loads(capture.getvalue()), {"restored_members": 2, "bytes":
                sum(len(entries[name]) for name in ("conversations-000.json", "conversations-001.json"))})
            for name in ("conversations-000.json", "conversations-001.json"):
                self.assertEqual(Path("private/restored", name).read_bytes(), entries[name])

    def test_build_concurrent_destination_is_not_overwritten(self):
        with workspace():
            source, _ = self.source()
            original = source.read_bytes()
            output = Path("private/compact")
            chmod = Path.chmod
            collided = []

            def competing_writer(path, mode):
                result = chmod(path, mode)
                if path.parent.name.startswith(".source-chat-") and not collided:
                    destination = output / path.name
                    destination.write_bytes(b"other backup")
                    collided.append(destination)
                return result

            with patch.object(Path, "chmod", competing_writer):
                with self.assertRaisesRegex(ValueError, "destination already exists"):
                    build(source, output, split_bytes=75)
            self.assertEqual(len(collided), 1)
            self.assertEqual(collided[0].read_bytes(), b"other backup")
            self.assertEqual(list(output.iterdir()), collided)
            self.assertEqual(source.read_bytes(), original)

    def test_restore_late_collision_keeps_existing_data_and_rolls_back(self):
        with workspace():
            source, _ = self.source()
            build(source, Path("private/compact"))
            manifest = Path("private/compact/source-chat-manifest.json")
            target = Path("private/restored")
            chmod = Path.chmod
            collided = target / "conversations-001.json"

            def competing_writer(path, mode):
                result = chmod(path, mode)
                if path.parent.name.startswith(".restore-chat-") and path.name == collided.name:
                    collided.write_bytes(b"existing chat")
                return result

            with patch.object(Path, "chmod", competing_writer):
                with self.assertRaisesRegex(ValueError, "destination already exists"):
                    restore(manifest, target)
            self.assertEqual(collided.read_bytes(), b"existing chat")
            self.assertEqual(list(target.iterdir()), [collided])
            self.assertTrue(manifest.is_file())

    def test_failed_publication_does_not_remove_another_writers_file(self):
        for changed in ("deleted", "replaced"):
            with self.subTest(changed=changed), workspace():
                source, _ = self.source()
                build(source, Path("private/compact"))
                manifest = Path("private/compact/source-chat-manifest.json")
                target = Path("private/restored")
                first = target / "conversations-000.json"
                link = os.link

                def fail_second(path, destination):
                    if destination.name == "conversations-001.json":
                        first.unlink()
                        if changed == "replaced":
                            first.write_bytes(b"other writer")
                        raise PermissionError("synthetic filesystem failure")
                    return link(path, destination)

                with patch("audit.source_archive.os.link", fail_second):
                    with self.assertRaisesRegex(PermissionError, "synthetic filesystem failure"):
                        restore(manifest, target)
                if changed == "deleted":
                    self.assertEqual(list(target.iterdir()), [])
                else:
                    self.assertEqual(list(target.iterdir()), [first])
                    self.assertEqual(first.read_bytes(), b"other writer")

    def test_short_chat_member_fails_without_publishing(self):
        with workspace():
            source, _ = self.source()
            original = source.read_bytes()
            open_member = zipfile.ZipFile.open

            def shortened(archive, name, mode="r", *args, **kwargs):
                if mode == "r" and isinstance(name, zipfile.ZipInfo):
                    return io.BytesIO(b"[]")
                return open_member(archive, name, mode, *args, **kwargs)

            with patch.object(zipfile.ZipFile, "open", shortened):
                with self.assertRaisesRegex(ValueError, "Chat member size mismatch"):
                    build(source, Path("private/compact"))
            self.assertEqual(list(Path("private/compact").iterdir()), [])
            self.assertEqual(source.read_bytes(), original)

    def test_module_entry_point_can_build_a_private_archive(self):
        module = Path(__file__).resolve().parents[1] / "audit/source_archive.py"
        with workspace():
            source, _ = self.source()
            capture = io.StringIO()
            with patch("sys.argv", ["source_archive", "build", str(source)]), redirect_stdout(capture):
                runpy.run_path(str(module), run_name="__main__")
            result = json.loads(capture.getvalue())
            self.assertEqual(result["chat_json_members"], 2)
            manifest = Path("private/compact/source-chat-manifest.json")
            self.assertTrue(manifest.is_file())
            self.assertEqual(restore(manifest, Path("private/restored"))["restored_members"], 2)

if __name__ == "__main__":
    unittest.main()
