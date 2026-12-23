import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

const css = readFileSync(new URL('../site/style.css', import.meta.url), 'utf8');
const app = readFileSync(new URL('../site/app.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('../site/index.html', import.meta.url), 'utf8');

test('every tab including both PnL tabs exists exactly once', () => {
  for (const page of ['overview', 'calendar', 'ranking', 'strategies']) {
    assert.equal(html.split(`data-page="${page}"`).length - 1, 1, page);
  }
});

test('final tab rules: uniform inactive background, one highlighted active tab', () => {
  const tail = css.slice(css.lastIndexOf('/* Tab state is authoritative'));
  assert.match(tail, /nav button\{background:transparent;color:var\(--muted\);border:1px solid transparent\}/);
  assert.match(tail, /nav button\[aria-current="page"\]\{background:#263d2b;color:var\(--accent\);border-color:#36543e\}/);
  // No PnL coloring in the authoritative tab block.
  assert.doesNotMatch(tail.split("}").filter(rule=>rule.includes("nav button")).join("}"), /pnl-positive|pnl-negative/);
});

test('sticky touch hover cannot recolor an inactive tab', () => {
  const tail = css.slice(css.lastIndexOf('/* Tab state is authoritative'));
  assert.match(tail, /@media\(hover:hover\)\{nav button:not\(\[aria-current="page"\]\):hover\{background:#1d2c22\}\}/);
  assert.match(tail, /@media\(hover:none\)\{nav button:not\(\[aria-current="page"\]\):hover\{background:transparent\}\}/);
});

test('selectPage sets aria-current exclusively and strips PnL classes from tabs', () => {
  const body = app.slice(app.indexOf('function selectPage'), app.indexOf('function selectPage') + 600);
  assert.match(body, /classList\.remove\('pnl-positive','pnl-negative'\)/);
  assert.match(body, /setAttribute\('aria-current','page'\)/);
  assert.match(body, /removeAttribute\('aria-current'\)/);
});

test('Wuxia navigation uses focus and selected state, not returns, and touch hover remains inert', () => {
  assert.match(css, /wuxia"\] nav button\[aria-current="page"\]\{color:var\(--accent\)/);
  assert.match(css, /@media\(hover:none\)\{:root\[data-theme="wuxia"\] nav button:not\(\[aria-current="page"\]\):hover\{background:transparent\}\}/);
});
