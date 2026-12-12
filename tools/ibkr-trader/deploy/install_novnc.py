"""Install the integrity-pinned official noVNC library without running npm hooks."""
import argparse
import json
from pathlib import Path, PurePosixPath
import shutil
import tarfile
import tempfile
from install_ibapi import download

VERSION = "1.7.0"
URL = "https://registry.npmjs.org/@novnc/novnc/-/novnc-1.7.0.tgz"
SHA256 = "32689f18d6abe96bc6530828a6bd0b9ae33bda07c083a6575ed255b5a8f2e903"


def unpack(archive, destination):
    """Accept only bounded regular package files; never extract links or paths."""
    files, total = {}, 0
    with tarfile.open(archive, "r:gz") as source:
        for entry in source:
            name = PurePosixPath(entry.name)
            if (not entry.isfile() or entry.issparse() or entry.name != name.as_posix()
                    or len(name.parts) < 2 or name.parts[0] != "package"
                    or any(part in (".", "..") for part in name.parts) or name.is_absolute()
                    or entry.name in files or len(files) >= 128 or entry.size > 2 * 1024**2):
                raise RuntimeError("Unexpected noVNC package member")
            total += entry.size
            if total > 2 * 1024**2:
                raise RuntimeError("Expanded noVNC package exceeds limit")
            files[entry.name] = source.extractfile(entry).read()
    metadata = json.loads(files.get("package/package.json", b"{}"))
    if metadata.get("name") != "@novnc/novnc" or metadata.get("version") != VERSION:
        raise RuntimeError("Unexpected noVNC version")
    for name in ("package/core/rfb.js", "package/core/util/logging.js", "package/LICENSE.txt"):
        if name not in files:
            raise RuntimeError("Incomplete noVNC package")
    # Validate the complete archive before writing any file.
    for name, content in files.items():
        target = Path(destination).joinpath(*PurePosixPath(name).parts[1:])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(0o644)


def install(target):
    target = Path(target)
    if target.is_symlink():
        raise RuntimeError("Unexpected noVNC directory link")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".novnc-", dir=target.parent) as folder:
        folder = Path(folder)
        archive, stage = folder / "vendor.tgz", folder / "library"
        download(URL, SHA256, archive, 2 * 1024**2)
        unpack(archive, stage)
        if target.exists():
            shutil.rmtree(target)
        stage.replace(target)
    print(json.dumps({"novnc_version": VERSION, "novnc_digest_verified": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    install(parser.parse_args().target)
