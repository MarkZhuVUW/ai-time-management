"""Make and restore a private, byte-exact chat-only archive; no attachments."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import zipfile

MEMBER = re.compile(r"conversations-\d{3}\.json\Z")
BLOCK = 1024 * 1024
DEFAULT_SPLIT = 40 * 1024 * 1024


def _private(path: Path) -> Path:
    root = Path.cwd().resolve() / "private"
    resolved = Path(path).resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("Output and backup inputs must remain inside private/, without symlink escape")
    return resolved


def _digest(path: Path) -> dict:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(BLOCK):
            digest.update(chunk)
            size += len(chunk)
    return {"bytes": size, "sha256": digest.hexdigest()}


def _name(name: str) -> str:
    if not isinstance(name, str) or not MEMBER.fullmatch(name):
        raise ValueError("Archive must contain only root conversations-###.json members")
    return name


def _publish(paths, target: Path) -> None:
    """Publish verified staged files without replacing any existing destination."""
    created = []
    try:
        for path in paths:
            destination = target / path.name
            path.chmod(0o600)
            try:
                # Unlike replace(), link() atomically fails if another writer
                # creates the destination after our initial existence check.
                os.link(path, destination)
            except FileExistsError as error:
                raise ValueError("Backup or restore destination already exists") from error
            created.append((path, destination))
    except BaseException:
        for path, destination in reversed(created):
            # Do not remove a destination that no longer names our staged file.
            try:
                if path.samefile(destination):
                    destination.unlink()
            except FileNotFoundError:
                pass
        raise


def build(source: Path, out: Path, split_bytes: int = DEFAULT_SPLIT) -> dict:
    source = _private(source)
    out = _private(out)
    if not source.is_file() or split_bytes < 1:
        raise ValueError("A source ZIP and positive shard size are required")
    if out == source or source.is_relative_to(out):
        raise ValueError("Output must not contain or overwrite its source")
    if out.exists() and (not out.is_dir() or any(out.glob("source-chat*"))):
        raise ValueError("Backup output already exists; choose another private directory")
    out.mkdir(parents=True, exist_ok=True)
    out.chmod(0o700)
    with tempfile.TemporaryDirectory(prefix=".source-chat-", dir=out) as temporary:
        stage = Path(temporary)
        combined = stage / "source-chat.zip"
        members = []
        with zipfile.ZipFile(source) as original:
            entries = []
            seen = set()
            for entry in original.infolist():
                pure = PurePosixPath(entry.filename.replace("\\", "/"))
                if pure.is_absolute() or ".." in pure.parts or (pure.parts and ":" in pure.parts[0]):
                    raise ValueError("Unsafe source archive path")
                if MEMBER.fullmatch(pure.name):
                    _name(entry.filename)
                    if entry.filename in seen or entry.flag_bits & 1:
                        raise ValueError("Duplicate or encrypted chat member")
                    seen.add(entry.filename)
                    entries.append(entry)
            if not entries:
                raise ValueError("Source has no conversations-###.json members")
            with zipfile.ZipFile(combined, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as backup:
                for entry in sorted(entries, key=lambda item: item.filename):
                    digest = hashlib.sha256()
                    count = 0
                    with original.open(entry) as reader, backup.open(entry.filename, "w", force_zip64=True) as writer:
                        while chunk := reader.read(BLOCK):
                            writer.write(chunk)
                            digest.update(chunk)
                            count += len(chunk)
                    if count != entry.file_size:
                        raise ValueError("Chat member size mismatch")
                    members.append({"name": entry.filename, "bytes": count, "sha256": digest.hexdigest()})
        parts = []
        with combined.open("rb") as reader:
            index = 0
            while chunk := reader.read(min(split_bytes, BLOCK)):
                part = stage / f"source-chat.zip.part{index:03d}"
                digest = hashlib.sha256()
                count = 0
                with part.open("xb") as writer:
                    while chunk:
                        writer.write(chunk)
                        digest.update(chunk)
                        count += len(chunk)
                        if count == split_bytes:
                            break
                        chunk = reader.read(min(split_bytes - count, BLOCK))
                parts.append({"name": part.name, "bytes": count, "sha256": digest.hexdigest()})
                index += 1
        manifest = {"schema_version": 1, "scope": "exact_chat_json_only_not_complete_export",
                    "source_zip": _digest(source), "chat_zip": {"name": combined.name, **_digest(combined)},
                    "selected_members": members, "split_bytes": split_bytes, "parts": parts}
        (stage / "source-chat-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        # Publish the manifest last, only after its archive and all parts.
        _publish(sorted(stage.iterdir(), key=lambda path: (
            path.name == "source-chat-manifest.json", path.name)), out)
    return manifest


def restore(manifest_path: Path, target: Path) -> dict:
    manifest_path = _private(manifest_path)
    target = _private(target)
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("schema_version") != 1 or not manifest.get("parts") or not manifest.get("selected_members"):
        raise ValueError("Invalid chat backup manifest")
    members = manifest["selected_members"]
    names = [_name(row["name"]) for row in members]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate members in manifest")
    if target.exists() and (not target.is_dir() or any((target / name).exists() for name in names)):
        raise ValueError("Restore would overwrite existing files")
    parts = []
    for index, row in enumerate(manifest["parts"]):
        if row["name"] != f"source-chat.zip.part{index:03d}":
            raise ValueError("Unexpected shard path or order")
        path = _private(manifest_path.parent / row["name"])
        if path == target or path.is_relative_to(target):
            raise ValueError("Restore target must not contain backup inputs")
        if _digest(path) != {key: row[key] for key in ("bytes", "sha256")}:
            raise ValueError("Shard hash or size mismatch; restore not started")
        parts.append(path)
    with tempfile.TemporaryDirectory(prefix=".restore-chat-", dir=manifest_path.parent) as temporary:
        stage = Path(temporary)
        combined = stage / "source-chat.zip"
        with combined.open("xb") as writer:
            for part in parts:
                with part.open("rb") as reader:
                    while chunk := reader.read(BLOCK):
                        writer.write(chunk)
        if _digest(combined) != {key: manifest["chat_zip"][key] for key in ("bytes", "sha256")}:
            raise ValueError("Combined archive hash mismatch")
        with zipfile.ZipFile(combined) as archive:
            archive_names = archive.namelist()
            if sorted(archive_names) != sorted(names):
                raise ValueError("Archive does not match selected chat members")
            for row in members:
                destination = stage / _name(row["name"])
                with archive.open(row["name"]) as reader, destination.open("xb") as writer:
                    while chunk := reader.read(BLOCK):
                        writer.write(chunk)
                if _digest(destination) != {key: row[key] for key in ("bytes", "sha256")}:
                    raise ValueError("Member hash mismatch; restore not started")
        target.mkdir(parents=True, exist_ok=True)
        target.chmod(0o700)
        _publish((stage / name for name in names), target)
    return {"restored_members": len(names), "bytes": sum(row["bytes"] for row in members)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build_parser = sub.add_parser("build")
    build_parser.add_argument("source", type=Path)
    build_parser.add_argument("--out", type=Path, default=Path("private/compact"))
    build_parser.add_argument("--split-bytes", type=int, default=DEFAULT_SPLIT)
    restore_parser = sub.add_parser("restore")
    restore_parser.add_argument("manifest", type=Path)
    restore_parser.add_argument("--out", type=Path, default=Path("private/raw/history-parts"))
    args = parser.parse_args()
    result = build(args.source, args.out, args.split_bytes) if args.command == "build" else restore(args.manifest, args.out)
    if args.command == "build":
        result = {"chat_json_members": len(result["selected_members"]), "chat_zip_bytes": result["chat_zip"]["bytes"],
                  "shards": len(result["parts"]), "scope": result["scope"]}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
