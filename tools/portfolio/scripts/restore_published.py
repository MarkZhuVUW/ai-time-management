"""Restore only the three intentionally published profile assets at build time.

The protected environment holds the already-public site content, not Git history
or account records. No values are printed or included in the source tree.
"""
import os
from pathlib import Path

ASSETS = {
    "index.html": ("PORTFOLIO_INDEX", "<!doctype html"),
    "resume.html": ("PORTFOLIO_RESUME", "<!doctype html"),
    "favicon.svg": ("PORTFOLIO_FAVICON", "<svg"),
}


def restore(site, config):
    payload = {}
    for name, (key, marker) in ASSETS.items():
        text = config.get(key, "")
        raw = text.encode("utf-8")
        if not raw or len(raw) > 48 * 1024 or marker not in text.lower() or "\x00" in text:
            raise ValueError("Protected published portfolio content is absent or invalid")
        target = site / name
        if target.is_symlink() or not target.is_file():
            raise ValueError("Invalid portfolio staging path")
        payload[target] = raw
    for target, raw in payload.items():
        target.write_bytes(raw)


if __name__ == "__main__":
    restore(Path(__file__).resolve().parents[1] / "site", os.environ)
