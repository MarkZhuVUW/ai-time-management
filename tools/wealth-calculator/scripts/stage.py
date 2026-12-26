"""Package only public assets. Each version has an independent ES module graph."""
from hashlib import sha256
import json
import gzip
import re
import base64
from pathlib import Path
import shutil
import sys
import subprocess

SITE = Path(__file__).resolve().parents[1] / 'site'
# Group related assets so gzip can reuse content within its compression window.
ASSETS = ['diagnostics.mjs', 'theme.js', 'styles.css', 'tax-data.mjs', 'tax.mjs', 'model.mjs', 'investment.mjs', 'parameters.mjs', 'fx.mjs', 'app.mjs', 'plan.mjs', 'view.mjs', 'chart-interaction.mjs', 'chart-colors.mjs', 'd3-charts.mjs']
target = Path(sys.argv[1])
digest = sha256()
PAGES = ['index.html']
# Bank reports require a live private endpoint. Only their static shell and
# JS are published; they deliberately never enter the offline worker.
ONLINE_ASSETS = ['expenses.mjs', 'expense-model.mjs', 'expenses.css']
ONLINE_PAGES = ['expenses.html']
for name in [*PAGES, *ASSETS, *ONLINE_ASSETS, *ONLINE_PAGES, 'sw.js']:
    digest.update(name.encode() + b'\0' + (SITE / name).read_bytes())
digest.update(Path(__file__).read_bytes())
version = digest.hexdigest()[:12]
assets = target / 'assets' / version
assets.mkdir(parents=True, exist_ok=True)
for name in ASSETS + ONLINE_ASSETS:
    shutil.copyfile(SITE / name, assets / name)
# Compact standalone CSS comments and formatting in the staged stylesheet.
# Preserve token-separating whitespace and quoted strings verbatim; the source
# remains readable, and the worker caches the exact staged resource.
css_file = assets / 'styles.css'
css = css_file.read_text(encoding='utf-8')
tokens = re.compile(r"""(?s)"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|/\*.*?\*/|\\.|[ \t\r\n\f]+""")
css_file.write_text(tokens.sub(lambda m: ' ' if m.group()[0].isspace() or m.group().startswith('/*') and not m.group().startswith('/*!') else m.group(), css), encoding='utf-8', newline='\n')
# Minify release JS; retain readable sources. Exact offline bundle bytes
# must still match the staged release and meet the unchanged 90 KB gate.
candidates = [SITE.parent/'node_modules', Path.cwd()/'tools/wealth-calculator/node_modules',
              Path.cwd()/'node_modules']
module_root = next((p for p in candidates if (p/'terser').exists()), None)
if module_root is None:
    raise SystemExit('Install the pinned build dependency terser@5.44.1')
subprocess.run(['node', '-e', """
const fs=require('node:fs'),path=require('node:path');
const terser=require(process.argv[1]+'/terser');
(async()=>{
 for(const name of process.argv.slice(3)){
  const file=path.resolve(process.argv[2],name);
  const result=await terser.minify(fs.readFileSync(file,'utf8'),{module:name.endsWith('.mjs'),compress:{passes:2},mangle:true,format:{comments:/@license|@preserve/}});
  if(!result.code)throw Error('Empty minified asset: '+name);
  fs.writeFileSync(file,result.code);
 }
})().catch(error=>{console.error(error);process.exitCode=1});
""", str(module_root.resolve()), str(assets.resolve()), *[name for name in ASSETS + ONLINE_ASSETS if name.endswith(('.js','.mjs'))]],check=True)
index = (SITE / 'index.html').read_text(encoding='utf-8')
updater_source = index.split('<script>', 1)[1].split('</script>', 1)[0]
# Use the same pinned minifier for the identical inline update coordinator on
# both offline pages. Keep debug sources readable, preserve the byte budget.
updater = subprocess.check_output(['node', '-e', """
const fs=require('node:fs'),terser=require(process.argv[1]+'/terser');
terser.minify(fs.readFileSync(0,'utf8'),{compress:{passes:2},mangle:true,format:{inline_script:true}}).then(r=>{
 if(!r.code)throw Error('Empty inline updater');process.stdout.write(r.code);
}).catch(e=>{console.error(e);process.exitCode=1});
""", str(module_root.resolve())], input=updater_source, text=True)
for name in PAGES:
    page = (SITE / name).read_text(encoding='utf-8').replace('name="release" content="dev"', f'name="release" content="{version}"')
    if name == 'index.html':
        page = page.replace(updater_source, updater, 1)
    else:
        page = page.replace('</head>', f'<script>{updater}</script></head>')
    for entry in ['app.mjs', 'plan.mjs', 'diagnostics.mjs', 'styles.css', 'theme.js']:
        page = page.replace(f'="./{entry}"', f'="./assets/{version}/{entry}"')
    (target / name).write_text(page, encoding='utf-8', newline='\n')
    (assets / name).write_text(page, encoding='utf-8', newline='\n')
for name in ONLINE_PAGES:
    page = (SITE / name).read_text(encoding='utf-8').replace('name="release" content="dev"', f'name="release" content="{version}"')
    for entry in ['expenses.mjs', 'diagnostics.mjs', 'expenses.css', 'styles.css', 'theme.js']:
        page = page.replace(f'="./{entry}"', f'="./assets/{version}/{entry}"')
    (target / name).write_text(page, encoding='utf-8', newline='\n')
# Old bookmarks serve the comparison page, not a third tab or cached document.
shutil.copyfile(target / 'index.html', target / 'overview.html')
shutil.copyfile(target / 'index.html', target / 'retirement.html')
(target / 'release.json').write_text(json.dumps({'version': version, 'worker': f'sw-{version}.js'}), encoding='utf-8', newline='\n')
files = [f'assets/{version}/{name}' for name in PAGES + ASSETS]
types = {'.html': 'text/html; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8'}
# Group the stylesheet, theme and HTML templates together to reuse selectors and markup in the gzip window.
packing_order = ['diagnostics.mjs','styles.css','theme.js','index.html','retirement.html','fx.mjs','parameters.mjs','app.mjs',
                 'plan.mjs','chart-interaction.mjs','chart-colors.mjs','d3-charts.mjs','view.mjs','investment.mjs','model.mjs',
                 'tax.mjs','tax-data.mjs']
bundle = {name: {'body': (target / name).read_text(encoding='utf-8'), 'type': types[Path(name).suffix]}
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
template = '\n'.join(line.strip() for line in (SITE / 'sw.js').read_text(encoding='utf-8').splitlines()
                     if line.strip() and not line.lstrip().startswith(('//', '/* Generated')))
# Compact only the executable template before inserting the exact bundle.
# Force double-quoted strings because the payload alphabet excludes double
# quotes, backslashes and backticks (but deliberately includes apostrophes).
template = subprocess.run(['node', '-e', """
const terser=require(process.argv[1]+'/terser');
let source='';process.stdin.setEncoding('utf8');process.stdin.on('data',x=>source+=x);
process.stdin.on('end',async()=>{try{
 const r=await terser.minify(source,{compress:{passes:2},mangle:true,format:{quote_style:2}});
 if(!r.code)throw Error('Empty worker');process.stdout.write(r.code)
}catch(e){console.error(e);process.exitCode=1}});
""", str(module_root.resolve())], input=template, text=True, capture_output=True, check=True).stdout
if '__RELEASE__' not in template or template.count('__FILES__')!=1 or template.count('__BUNDLE_GZIP__')!=1:
    raise SystemExit('Offline worker markers changed during compaction')
if '"__BUNDLE_GZIP__"' not in template:
    raise SystemExit('Offline worker payload must retain double quotes')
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
    worker = render_worker(compress(payload,numiterations=30))
if len(worker.encode()) >= 90000:
    raise SystemExit(f'Compressed offline worker exceeds its 90,000-byte limit ({len(worker.encode())} bytes)')
print(f'Offline worker: {len(worker.encode())} bytes; raw bundle: {sum(len(v["body"].encode()) for v in bundle.values())} bytes')
(target / 'sw.js').write_text(worker, encoding='utf-8', newline='\n')
(target / f'sw-{version}.js').write_text(worker, encoding='utf-8', newline='\n')
# A pre-versioning home-screen bookmark may still bootstrap from the old module URL.
(target / 'app.mjs').write_text(f'const u = new URL(location.href); u.searchParams.set("v","{version}");'
                               'if (u.href !== location.href) location.replace(u.href);', encoding='utf-8', newline='\n')
print(version)
