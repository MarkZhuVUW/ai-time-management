'use strict';
(() => {
  // This static site has no log server. Keep only fixed event counts on this
  // device, never message text, URL, stack, visitor identity or other app data.
  const diagnosticKey = 'portfolio-diagnostics-v1';
  const kinds = ['script_error', 'resource_error', 'unhandled_rejection',
    'theme_read_error', 'theme_write_error', 'diagnostics_storage_error',
    'diagnostics_invalid', 'missing_required_element'];
  const dayMs = 86400000, retention = 15, cap = 9999;
  const day = ms => new Date(ms).toISOString().slice(0, 10);
  const recent = (value, now) => {
    const result = {};
    if (!value || typeof value !== 'object' || Array.isArray(value)) return result;
    for (let offset = 0; offset < retention; offset++) {
      const date = day(now - offset * dayMs);
      const source = value[date];
      if (!source || typeof source !== 'object' || Array.isArray(source)) continue;
      const counts = {};
      for (const kind of kinds) {
        if (Number.isSafeInteger(source[kind]) && source[kind] > 0)
          counts[kind] = Math.min(cap, source[kind]);
      }
      if (Object.keys(counts).length) result[date] = counts;
    }
    return result;
  };
  let counts = {};
  let storageFailed = false;
  const bump = (kind, now = Date.now()) => {
    const row = counts[day(now)] ||= {};
    row[kind] = Math.min(cap, (row[kind] || 0) + 1);
  };
  const persist = () => {
    if (storageFailed) return;
    try { localStorage.setItem(diagnosticKey, JSON.stringify(counts)); }
    catch { storageFailed = true; bump('diagnostics_storage_error'); }
  };
  try {
    const stored = localStorage.getItem(diagnosticKey);
    if (stored !== null) {
      try {
        const parsed = JSON.parse(stored);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('invalid');
        counts = recent(parsed, Date.now());
      } catch { bump('diagnostics_invalid'); }
      // Also age out records when the next visit has no new errors.
      if (JSON.stringify(counts) !== stored) persist();
    }
  } catch { storageFailed = true; bump('diagnostics_storage_error'); }
  const record = kind => {
    counts = recent(counts, Date.now());
    bump(kind);
    persist();
  };
  addEventListener('error', event => record(event.target === window ? 'script_error' : 'resource_error'), true);
  addEventListener('unhandledrejection', () => record('unhandled_rejection'));

  const button = document.querySelector('#theme');
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  let preference = null;
  try { preference = localStorage.getItem('portfolio-theme'); } catch { record('theme_read_error'); }
  const apply = dark => { document.body.classList.toggle('dark', dark); button?.setAttribute('aria-pressed', String(dark)); };
  apply(preference === 'dark' || (preference !== 'light' && media.matches));
  button?.addEventListener('click', () => { const dark = !document.body.classList.contains('dark'); apply(dark); preference = dark ? 'dark' : 'light'; try { localStorage.setItem('portfolio-theme', preference); } catch { record('theme_write_error'); } });
  media.addEventListener('change', e => { if (!preference) apply(e.matches); });
  const bar = document.querySelector('#scroll-progress');
  const progress = () => { const total = document.documentElement.scrollHeight - innerHeight; if (bar) bar.style.width = (total > 0 ? Math.max(0, Math.min(100, scrollY / total * 100)) : 0) + '%'; };
  addEventListener('scroll', progress, {passive:true}); addEventListener('resize', progress); progress();
  if ('IntersectionObserver' in window && !motion.matches) {
    const observer = new IntersectionObserver(entries => { for (const entry of entries) if (entry.isIntersecting) { entry.target.classList.add('reveal'); observer.unobserve(entry.target); } }, {threshold:0.1});
    document.querySelectorAll('.case, .job-detail, .skill-grid article, .education-grid article').forEach(el => observer.observe(el));
  }
  const year = document.querySelector('#year');
  if (year) year.textContent = String(new Date().getFullYear());
  else record('missing_required_element');
})();
