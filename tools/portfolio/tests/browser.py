from pathlib import Path
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from threading import Thread
from functools import partial
import argparse, os
from playwright.sync_api import sync_playwright
p=argparse.ArgumentParser();p.add_argument('--engine',choices=['chromium','webkit','all'],default='all');p.add_argument('--chromium-path');p.add_argument('--screenshots');args=p.parse_args()
root=Path(os.environ.get("PORTFOLIO_SITE", "dist/portfolio")).resolve()
server=ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=str(root.parent)));Thread(target=server.serve_forever,daemon=True).start();url=f'http://127.0.0.1:{server.server_port}/{root.name}/'
try:
 with sync_playwright() as pw:
  for engine in (['chromium','webkit'] if args.engine=='all' else [args.engine]):
   opts={'executable_path':args.chromium_path,'args':['--no-sandbox']} if engine=='chromium' and args.chromium_path else {}
   browser=getattr(pw,engine).launch(**opts)
   for width,height in [(1440,1000),(768,1024),(390,844),(320,700)]:
    context=browser.new_context(viewport={'width':width,'height':height},color_scheme='light',reduced_motion='reduce');page=context.new_page();errors=[];page.on('pageerror',lambda e: errors.append(str(e)));assert page.goto(url).ok
    assert page.locator('h1').is_visible() and page.locator('h1').inner_text().strip();assert page.locator('.job').count()==5;assert page.locator('.case').count()==3
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1'),f'overflow {width}'
    links=page.get_by_role('navigation').get_by_role('link')
    boxes=[link.bounding_box() for link in links.all() if link.is_visible()]
    assert len(boxes)>=2, f'missing navigation at {width}'
    for left,right in zip(boxes,boxes[1:]):
     assert right['x']>=left['x']+left['width']+7 or right['y']>=left['y']+left['height']+7, f'joined navigation links at {width}'
    assert page.locator('.flow path').evaluate('(el)=>getComputedStyle(el).animationName')=='none'
    if page.locator('.template-hero').count():
     download=page.get_by_role('link',name='Download résumé').first.bounding_box()
     assert 0<page.locator('#impact h2').bounding_box()['y']-download['y']-download['height']<100
    assert page.get_by_role('link',name='Download résumé').first.get_attribute('href')=='resume.pdf';assert page.request.get(url+'resume.pdf').ok
    if args.screenshots and width in [1440,390]:
     Path(args.screenshots).mkdir(parents=True,exist_ok=True);page.screenshot(path=str(Path(args.screenshots)/f'{engine}-{width}.png'),full_page=False)
    page.evaluate("localStorage.setItem('portfolio-test-isolation','unchanged')")
    page.locator('#theme').click();assert page.locator('body').evaluate('(el)=>el.classList.contains("dark")');page.reload();assert page.locator('body').evaluate('(el)=>el.classList.contains("dark")');page.locator('#theme').click();assert not page.locator('body').evaluate('(el)=>el.classList.contains("dark")')
    assert page.evaluate("localStorage.getItem('portfolio-test-isolation')")=='unchanged'
    page.get_by_role('navigation').get_by_role('link',name='Experience').click();assert page.evaluate('location.hash')=='#experience'
    assert not errors,errors;context.close()
   # Real browser fault injection; the regular viewports must remain error-free.
   # This seed contains no visitor data; unknown fields, expired dates and future
   # dates must disappear, and event payloads must never be persisted.
   ctx=browser.new_context(viewport={'width':390,'height':844})
   ctx.add_init_script("Date.now = () => Date.parse('2026-08-20T12:00:00Z')")
   page=ctx.new_page();assert page.goto(url).ok
   seed=page.evaluate('''() => {
    const iso = offset => new Date(Date.now()+offset*86400000).toISOString().slice(0,10);
    const dates = {today:iso(0),oldest:iso(-14),expired:iso(-15),future:iso(1)};
    localStorage.setItem('portfolio-diagnostics-v1', JSON.stringify({
     [dates.today]:{script_error:9998,raw:'synthetic private payload',theme_write_error:-1},
     [dates.oldest]:{resource_error:3},[dates.expired]:{script_error:9},
     [dates.future]:{script_error:9}
    }));
    localStorage.setItem('portfolio-test-isolation','unchanged');
    return dates;
   }''')
   page.reload()
   page.evaluate('''() => {
    dispatchEvent(new ErrorEvent('error',{message:'synthetic private payload',filename:'https://example.invalid/private'}));
    dispatchEvent(new ErrorEvent('error',{message:'synthetic private payload'}));
    const image=document.createElement('img'); document.body.append(image);
    image.dispatchEvent(new Event('error')); image.remove();
    dispatchEvent(new Event('unhandledrejection'));
   }''')
   expected={seed['today']:{'script_error':9999,'resource_error':1,'unhandled_rejection':1},seed['oldest']:{'resource_error':3}}
   assert page.evaluate("JSON.parse(localStorage.getItem('portfolio-diagnostics-v1'))")==expected
   page.reload()
   assert page.evaluate("JSON.parse(localStorage.getItem('portfolio-diagnostics-v1'))")==expected
   assert page.evaluate("localStorage.getItem('portfolio-test-isolation')")=='unchanged'
   page.evaluate("localStorage.setItem('portfolio-diagnostics-v1','not JSON')")
   page.reload()
   assert page.evaluate("JSON.parse(localStorage.getItem('portfolio-diagnostics-v1'))")=={seed['today']:{'diagnostics_invalid':1}}
   ctx.close()
   ctx=browser.new_context(viewport={'width':390,'height':844})
   ctx.add_init_script("Storage.prototype.getItem=function(){throw new Error('blocked')}; Storage.prototype.setItem=function(){throw new Error('blocked')}")
   page=ctx.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)));assert page.goto(url).ok
   before=page.locator('#theme').get_attribute('aria-pressed');page.locator('#theme').click();assert page.locator('#theme').get_attribute('aria-pressed')!=before
   assert not errors;ctx.close()
   ctx=browser.new_context(java_script_enabled=False,viewport={'width':390,'height':844});page=ctx.new_page();page.goto(url);assert page.locator('h1').is_visible() and page.locator('h1').inner_text().strip();assert page.get_by_role('link',name='Download résumé').first.is_visible();ctx.close();browser.close();print(f'{engine}: 4 responsive viewports, theme persistence, PDF, navigation, no-JS and 15-day diagnostics passed')
finally: server.shutdown()
