from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
import os
ROOT=Path(os.environ.get("PORTFOLIO_SITE", "dist/portfolio")).resolve()
class Doc(HTMLParser):
 def __init__(self): super().__init__();self.ids=set();self.links=[]
 def handle_starttag(self,tag,attrs):
  a=dict(attrs)
  if 'id' in a:
   assert a['id'] not in self.ids, f'Duplicate ID {a["id"]}'
   self.ids.add(a['id'])
  for key in ('href','src'):
   if key in a:self.links.append(a[key])
for file in ROOT.glob('*.html'):
 parser=Doc(); source=file.read_text();parser.feed(source)
 for link in parser.links:
  url=urlsplit(link)
  if url.scheme or url.netloc:
   assert url.scheme=='https' and url.netloc in {'www.linkedin.com','github.com'}, f'Unexpected external URL: {link}'
   continue
  if not url.path:
   if url.fragment:assert url.fragment in parser.ids, f'{file.name}: missing {link}'
  else:
   target=(ROOT/url.path).resolve()
   assert target.parent==ROOT and target.is_file(),f'{file.name}: missing or out-of-scope {link}'
 assert '<title>' in source and 'lang="en-AU"' in source
 assert 'wealth-calculator' not in source and 'history-data' not in source
assert (ROOT/'resume.pdf').read_bytes().startswith(b'%PDF-')
assert {f.name for f in ROOT.iterdir()}=={'index.html','styles.css','main.js','favicon.svg','resume.html','resume.pdf'}
print('Static checks passed; public asset allowlist and same-directory links verified.')
