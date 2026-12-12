'use strict';
(() => {
  const button = document.querySelector('#theme');
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  let preference = null;
  try { preference = localStorage.getItem('portfolio-theme'); } catch { /* private browsing */ }
  const apply = dark => { document.body.classList.toggle('dark', dark); button?.setAttribute('aria-pressed', String(dark)); };
  apply(preference === 'dark' || (preference !== 'light' && media.matches));
  button?.addEventListener('click', () => { const dark = !document.body.classList.contains('dark'); apply(dark); preference = dark ? 'dark' : 'light'; try { localStorage.setItem('portfolio-theme', preference); } catch { /* optional persistence */ } });
  media.addEventListener('change', e => { if (!preference) apply(e.matches); });
  const bar = document.querySelector('#scroll-progress');
  const progress = () => { const total = document.documentElement.scrollHeight - innerHeight; if (bar) bar.style.width = (total > 0 ? Math.max(0, Math.min(100, scrollY / total * 100)) : 0) + '%'; };
  addEventListener('scroll', progress, {passive:true}); addEventListener('resize', progress); progress();
  if ('IntersectionObserver' in window && !motion.matches) {
    const observer = new IntersectionObserver(entries => { for (const entry of entries) if (entry.isIntersecting) { entry.target.classList.add('reveal'); observer.unobserve(entry.target); } }, {threshold:0.1});
    document.querySelectorAll('.case, .job-detail, .skill-grid article, .education-grid article').forEach(el => observer.observe(el));
  }
  document.querySelector('#year').textContent = String(new Date().getFullYear());
})();
