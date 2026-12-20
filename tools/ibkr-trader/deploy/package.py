"""Package only reviewed runtime files, never configuration, journals or credentials."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile

STATIC = {"index.html", "app.js", "model.js", "style.css", "icon.svg", "manifest.webmanifest",
          "gateway.html", "gateway.js", "gateway.css", "gateway-input.js"}
RETIRED = {"engine.py", "journal.py"}


def build(source, revision, output):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Expected full commit SHA")
    source = Path(source)
    paths = sorted([p for p in (source / "rad").glob("*.py") if p.name not in RETIRED] +
                   [source / "site" / name for name in STATIC])
    if not (source / "rad/server.py") in paths:
        raise ValueError("Missing application entry point")
    payloads = {}
    for path in paths:
        name = path.relative_to(source).as_posix()
        # Fail in CI, not on the host: receiver only accepts these names.
        if name.startswith("rad/") and not re.fullmatch(r"rad/[a-z_]+[.]py", name):
            raise ValueError("Runtime module name rejected by receiver: " + name)
        if path.is_symlink() or not path.is_file():
            raise ValueError("Runtime files must be regular files")
        payloads[path.relative_to(source).as_posix()] = path.read_bytes()
    manifest = {"revision": revision, "files": {
        name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()}}
    payloads["release.json"] = json.dumps(manifest, sort_keys=True).encode()
    with tarfile.open(output, "w:gz") as archive:
        for name, data in sorted(payloads.items()):
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode, entry.mtime = len(data), 0o644, 0
            archive.addfile(entry, io.BytesIO(data))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("revision")
    parser.add_argument("output")
    args = parser.parse_args()
    build(Path(__file__).resolve().parent.parent, args.revision, args.output)

