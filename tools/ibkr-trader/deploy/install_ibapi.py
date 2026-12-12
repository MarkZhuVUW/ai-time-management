"""Install the pinned official IBKR SDK, not an unofficial PyPI ibapi release."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.request import urlopen

URL = "https://download2.interactivebrokers.com/installers/tws-api/stable/tws-api-stable-linux-x64.sh"
SHA256 = "d92c9111a5adefd8187c0f65d5ed6f4496e6f9af3f685d9e809bf632703a34d4"


def download(url, digest, destination, maximum):
    hasher, total = hashlib.sha256(), 0
    with urlopen(url, timeout=60) as response, Path(destination).open("wb") as stream:
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > maximum:
                raise RuntimeError("Vendor installer exceeds size cap")
            hasher.update(chunk)
            stream.write(chunk)
    if hasher.hexdigest() != digest:
        raise RuntimeError("Vendor installer digest changed; review before upgrading")


def install(target=None):
    with tempfile.TemporaryDirectory(prefix="rad-official-sdk-") as folder:
        root = Path(folder)
        installer, source = root / "sdk.sh", root / "sdk"
        download(URL, SHA256, installer, 100 * 1024 * 1024)
        subprocess.run(["bash", str(installer), "-q", "-dir", str(source)], check=True, timeout=180)
        command = [sys.executable, "-m", "pip", "install", str(source / "source/pythonclient")]
        if target:
            command += ["--target", str(target)]
        subprocess.run(command, check=True, timeout=180)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--target")
    install(parser.parse_args().target)
