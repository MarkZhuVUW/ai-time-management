"""Package only public assets. Each version has an independent ES module graph."""
from hashlib import sha256
import json
import gzip
import base64
from pathlib import Path
import shutil
import sys

SITE = Path(__file__).resolve().parents[1] / 'site'
# Group related assets so gzip can reuse content within its compression window.
ASSETS = ['theme.js', 'styles.css', 'tax-data.mjs', 'tax.mjs', 'model.mjs', 'investment.mjs', 'parameters.mjs', 'fx.mjs', 'app.mjs', 'retirement.mjs', 'view.mjs', 'sensitivity.mjs']
target = Path(sys.argv[1])
digest = sha256()
PAGES = ['index.html', 'retirement.html']
for name in [*PAGES, *ASSETS, 'sw.js']:
    digest.update(name.encode() + b'\0' + (SITE / name).read_bytes())
digest.update(Path(__file__).read_bytes())
version = digest.hexdigest()[:12]
assets = target / 'assets' / version
assets.mkdir(parents=True, exist_ok=True)
for name in ASSETS:
    shutil.copyfile(SITE / name, assets / name)
index = (SITE / 'index.html').read_text()
updater = index.split('<script>', 1)[1].split('</script>', 1)[0]
for name in PAGES:
    page = (SITE / name).read_text().replace('name="release" content="dev"', f'name="release" content="{version}"')
    if name != 'index.html':
        page = page.replace('</head>', f'<script>{updater}</script></head>')
    for entry in ['app.mjs', 'retirement.mjs', 'styles.css', 'theme.js']:
        page = page.replace(f'="./{entry}"', f'="./assets/{version}/{entry}"')
    (target / name).write_text(page)
    (assets / name).write_text(page)
# Old bookmarks serve the comparison page, not a third tab or cached document.
shutil.copyfile(target / 'index.html', target / 'overview.html')
(target / 'release.json').write_text(json.dumps({'version': version, 'worker': f'sw-{version}.js'}))
files = [f'assets/{version}/{name}' for name in PAGES + ASSETS]
types = {'.html': 'text/html; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8'}
# Put the two pages last so their shared updater remains in the gzip window.
packing_order = ['theme.js','index.html','retirement.html','fx.mjs','parameters.mjs','app.mjs',
                 'sensitivity.mjs','retirement.mjs','view.mjs','investment.mjs','model.mjs',
                 'tax.mjs','tax-data.mjs','styles.css']
bundle = {name: {'body': (target / name).read_text(), 'type': types[Path(name).suffix]}
          for name in sorted(files, key=lambda path: packing_order.index(Path(path).name))}
alphabet = ''.join(chr(i) for i in range(33, 127) if i not in (34, 92, 96))
def encode91(data):
    b = n = 0
    out = []
    for byte in data:
        b |= byte << n
        n += 8
        if n > 13:
            v = b & 8191
            bits = 13 if v > 88 else 14
            v = b & ((1 << bits) - 1)
            b >>= bits
            n -= bits
            out.extend((alphabet[v % 91], alphabet[v // 91]))
    if n:
        out.append(alphabet[b % 91])
        if n > 7 or b > 90:
            out.append(alphabet[b // 91])
    return ''.join(out)
# Exact lossless NUL-delimited records avoid JSON escaping in large JS/HTML bodies.
parts = [part for name, asset in bundle.items() for part in (name, asset['type'], asset['body'])]
if any(chr(0) in part for part in parts):
    raise SystemExit('Unexpected NUL in a text asset')
payload = chr(0).join(parts).encode('utf-8')
# Strip standalone comments and indentation from the worker template only.
# Never rewrite the bundled release assets.
template = '\n'.join(line.strip() for line in (SITE / 'sw.js').read_text().splitlines()
                     if line.strip() and not line.lstrip().startswith(('//', '/* Generated')))
def render_worker(compressed):
    return (template.replace('__RELEASE__', version)
            .replace('__FILES__', json.dumps(files))
            .replace('__BUNDLE_GZIP__', encode91(compressed)))

worker = render_worker(gzip.compress(payload, mtime=0))
if len(worker.encode()) >= 90000:
    try:
        from zopfli.gzip import compress
    except ImportError:
        raise SystemExit('Install the build-only dependency: python3 -m pip install zopfli==0.4.3') from None
    worker = render_worker(compress(payload))
if len(worker.encode()) >= 90000:
    raise SystemExit('Compressed offline worker exceeds its 90,000-byte limit')
print(f'Offline worker: {len(worker.encode())} bytes; raw bundle: {sum(len(v["body"].encode()) for v in bundle.values())} bytes')
(target / 'sw.js').write_text(worker)
(target / f'sw-{version}.js').write_text(worker)
# A pre-versioning home-screen bookmark may still bootstrap from the old module URL.
(target / 'app.mjs').write_text(f'const u = new URL(location.href); u.searchParams.set("v","{version}");'
                               'if (u.href !== location.href) location.replace(u.href);')
print(version)
