"""Run from repository root with PYTHONPATH=. python tests/report_browser.py."""
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from audit.report import ROOT, generate

def run():
    with TemporaryDirectory() as temp, sync_playwright() as p:
        out = Path(temp)
        generate(ROOT / 'examples/scenarios.synthetic.json', out)
        for name, options in [
            ('chromium', {'viewport': {'width': 1440, 'height': 900}}),
            ('webkit', p.devices['iPhone 13']),
        ]:
            browser = getattr(p, name).launch()
            page = browser.new_page(**options)
            requests = []
            page.on('request', lambda r: requests.append(r.url))
            page.goto((out / 'calculator.html').as_uri())
            result = page.locator('output')
            expect(result).to_contain_text('6.0 分钟/周')
            coverage = page.get_by_label('能替代的比例')
            coverage.fill('0')
            expect(result).to_contain_text('多用 2.0 分钟/周')
            assert result.inner_text().count('回本') == 1
            coverage.fill('2')
            expect(coverage).to_have_attribute('aria-invalid', 'true')
            expect(result).to_contain_text('0 到 1')
            expect(page.locator('svg')).to_be_hidden()
            expect(page.locator('svg rect')).to_have_count(0)
            coverage.fill('1')
            expect(result).to_contain_text('14.0 分钟/周')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            expect(coverage).to_have_attribute('aria-invalid', 'false')
            frequency = page.get_by_label('仍需人工核查次数')
            frequency.fill('20')
            expect(page.locator('small')).to_contain_text('已截断')
            expect(result).to_contain_text('158.0 分钟/周')
            frequency.fill('')
            expect(result).to_contain_text('仍需人工核查次数')
            expect(frequency).to_have_attribute('aria-invalid', 'true')
            page.reload()
            expect(coverage).to_have_value('0.5')
            assert all(url.startswith('file:') for url in requests)
            browser.close()
            print(name, 'offline scenario entry, invalid fields, negative savings and recovery passed')
if __name__ == '__main__':
    run()
