"""Build the public portfolio from an explicit allowlist. PDF is generated, not committed."""
import argparse
import re
import shutil
from pathlib import Path
from playwright.sync_api import sync_playwright

parser = argparse.ArgumentParser()
parser.add_argument("destination", type=Path)
parser.add_argument("--chromium-path")
args = parser.parse_args()
source = Path(__file__).resolve().parents[1] / "site"
destination = args.destination.resolve()
public = {"index.html", "styles.css", "main.js", "favicon.svg", "resume.html"}
assert {f.name for f in source.iterdir()} == public, "Unexpected source asset; review the public allowlist."
destination.mkdir(parents=True, exist_ok=True)
assert not any(destination.iterdir()), "Staging destination must be empty."
for name in sorted(public):
    shutil.copyfile(source / name, destination / name)
with sync_playwright() as pw:
    opts = {"executable_path": args.chromium_path, "args": ["--no-sandbox"]} if args.chromium_path else {}
    browser = pw.chromium.launch(**opts)
    try:
        page = browser.new_page()
        page.goto((destination / "resume.html").as_uri())
        page.pdf(path=str(destination / "resume.pdf"), format="A4", prefer_css_page_size=True, print_background=True)
    finally:
        browser.close()
pdf = (destination / "resume.pdf").read_bytes()
assert pdf.startswith(b"%PDF-")
assert len(re.findall(rb"/Type\s*/Page\b", pdf)) == 2, "Public resume must remain two pages."
assert {f.name for f in destination.iterdir()} == public | {"resume.pdf"}
print("Staged six public assets, including a two-page resume.")
