"""Refresh the public tax snapshot atomically. Run from Wealth CI when relevant code changes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urljoin, urlsplit

from lxml import html

IRD = 'https://www.ird.govt.nz/'
ATO = 'https://www.ato.gov.au/'
SUPER = ATO+'individuals-and-families/super-for-individuals-and-families/super/growing-and-keeping-track-of-your-super/caps-limits-and-tax-on-super-contributions/'
SOURCES = {
    'nzIncome': IRD+'income-tax/income-tax-for-individuals/tax-codes-and-tax-rates-for-individuals/tax-rates-for-individuals',
    'acc': IRD+'income-tax/income-tax-for-individuals/acc-clients-and-carers/acc-earners-levy-rates',
    'esct': IRD+'digital-service-providers/services-catalogue/returns-and-information/payday-filing/payroll-calculations-and-business-rules',
    'auIncome': ATO+'tax-rates-and-codes/tax-rates-australian-residents',
    'auCuts': ATO+'about-ato/new-legislation/in-detail/individuals/personal-income-tax-new-tax-cuts-for-every-australian-taxpayer',
    'cap': ATO+'tax-rates-and-codes/key-superannuation-rates-and-thresholds/contributions-caps',
    'mls': ATO+'individuals-and-families/medicare-and-private-health-insurance/medicare-levy-surcharge/medicare-levy-surcharge-income-thresholds-and-rates',
    'medLow': ATO+'individuals-and-families/medicare-and-private-health-insurance/medicare-levy/medicare-levy-reduction/medicare-levy-reduction-for-low-income-earners',
    'ppr': 'https://www.sro.vic.gov.au/about-us/rates-and-statistics/current-rates/land-transfer-duty-principal-place-residence-current-rates',
    'generalDuty': 'https://www.sro.vic.gov.au/about-us/rates-and-statistics/current-rates/land-transfer-duty-non-principal-place-residence-current-rates',
    'div293': SUPER+'division-293-tax-on-concessional-contributions-by-high-income-earners',
    'contrib': SUPER+'understanding-concessional-and-non-concessional-contributions',
}

OUTPUT = Path(__file__).resolve().parents[1] / 'site' / 'tax-data.mjs'


def download(url):
    return subprocess.check_output(['curl', '--fail', '--silent', '--show-error',
                                    '--location', '--proto', '=https', '--retry', '2',
                                    '--max-time', '55', url])


def plain(element):
    return ' '.join(' '.join(element.itertext()).split())


def rows(table):
    return [[plain(cell) for cell in tr.xpath('./th|./td')] for tr in table.xpath('.//tr')]


def number(s):
    return float(s.replace(',', ''))


def amounts(s):
    return [number(n) for n in re.findall(r'\$([\d,]+(?:\.\d+)?)', s)]


def match(pattern, s):
    found = re.search(pattern, s, re.I)
    if not found:
        raise ValueError(f'Unrecognised official wording: {s[:120]}')
    return found[1]


def percent(s):
    rate = float(match(r'(\d+(?:\.\d+)?)\s*%', s))
    if not 0 <= rate <= 100:
        raise ValueError('Invalid percentage')
    return rate


def dated_year(s):
    return int(match(r'(20\d\d)', s))


def put(series, year, value):
    if year in series and value != series[year]:
        raise ValueError(f'Conflicting entries for {year}')
    series[year] = value


def bands(data, australian=False):
    result = []
    previous = -1
    for i, (interval, rule) in enumerate(data):
        nums = amounts(interval)
        upper = None if re.search('over|upwards', interval, re.I) else nums[-1]
        if (i and nums[0] != previous + 1) or (upper is not None and upper <= previous):
            raise ValueError(f'Non-contiguous income bracket: {interval}')
        if upper is None and i != len(data) - 1:
            raise ValueError('Open-ended intermediate band')
        rate = (0 if rule == 'Nil' else float(match(r'([\d.]+)c for each', rule))) if australian else percent(rule)
        if not 0 <= rate <= 100:
            raise ValueError('Invalid tax rate')
        result.append([upper, rate])
        previous = upper
    if len(result) < 2 or result[-1][0] is not None:
        raise ValueError('Missing top band')
    return result


def tax_tables(docs):
    tables = {key: doc.xpath('//table') for key, doc in docs.items()}
    data = {key: {} for key in ['nzIncome','acc','esct','auIncome','medicare','mls','medLow','cap']}
    for table in tables['nzIncome']:
        title = table.xpath('string(preceding::*[self::h2 or self::h3 or self::h4][1])')
        if title.startswith('From 1 April'):
            put(data['nzIncome'], dated_year(title), bands(rows(table)[1:]))

    rates, caps = {}, {}
    for table in tables['acc']:
        header, *body = rows(table)
        for row in body:
            if '1 April' not in row[0] or dated_year(row[0]) < 2024:
                continue
            year = dated_year(row[0])
            if 'Levy rate' in header:
                put(rates, year, percent(row[1]))
            if 'Maximum earnings' in header:
                cap, maximum = amounts(row[1])[0], amounts(row[2])[0]
                put(caps, year, (cap, maximum))
    if rates.keys() != caps.keys():
        raise ValueError('ACC tables disagree')
    for year, rate in rates.items():
        cap, maximum = caps[year]
        if abs(cap * rate / 100 - maximum) > 0.02:
            raise ValueError('ACC maximum does not match rate')
        data['acc'][year] = [rate, cap]

    for link in docs['esct'].xpath('//a[contains(@href,".pdf")]'):
        title = plain(link)
        if 'Payroll Calculations' not in title or '1 April' not in title:
            continue
        url = urljoin(SOURCES['esct'], link.get('href'))
        if urlsplit(url).netloc != 'www.ird.govt.nz':
            raise ValueError('Unexpected IRD document host')
        pdf = download(url)
        pdf_text = subprocess.run(['pdftotext','-layout','-','-'],input=pdf,
                                  check=True,capture_output=True).stdout.decode()
        section = pdf_text.split('ESCT and RSCT rate threshold')[-1].split('\n\n\n')[0]
        entries = re.findall(r'^\s*(\$[\d,]+\s*(?:[-–]\s*\$[\d,]+|upwards))\s+([\d.]+%)', section, re.M)
        put(data['esct'], dated_year(title), bands(entries))

    for table in tables['auIncome']:
        title = table.xpath('string(caption)')
        if not re.fullmatch(r'Resident tax rates 20\d\d[–-]\d\d', title):
            continue
        year = dated_year(title)
        if year >= 2024:
            put(data['auIncome'], year, bands(rows(table)[1:], True))
            note = plain(table.xpath('following::p[1]')[0])
            put(data['medicare'], year, percent(match(r'Medicare levy of ([\d.]+%)', note)))
    # When ATO publishes a complete resident table, it takes precedence over the reform notice.
    if 2027 not in data['auIncome']:
        notices = ' '.join(plain(e) for e in docs['auCuts'].xpath('//li'))
        rate = float(match(r'From 1 July 2027, the 15 per cent rate will be reduced further to (\d+) per cent', notices))
        new = [row[:] for row in data['auIncome'][2026]]
        if new[1][1] != 15:
            raise ValueError('Reform notice and base table disagree')
        new[1][1] = rate
        data['auIncome'][2027] = new

    for table in tables['cap']:
        if 'Table 1.1:' in table.xpath('string(caption)'):
            for yr, _, age, cap in rows(table)[1:]:
                if dated_year(yr) >= 2024 and age == 'All ages':
                    put(data['cap'], dated_year(yr), amounts(cap)[0])
    for table in tables['mls']:
        caption = table.xpath('string(caption)')
        if 'MLS income thresholds and rates for' not in caption or dated_year(caption) < 2024:
            continue
        _, single, _, rates_row = rows(table)
        if single[0] != 'Single threshold' or rates_row[0] != 'Medicare levy surcharge':
            raise ValueError('Unrecognised MLS table')
        limits = [amounts(s)[-1] for s in single[1:-1]] + [None]
        put(data['mls'], dated_year(caption), list(zip(limits, map(percent, rates_row[1:]), strict=True)))
    for table in tables['medLow']:
        if 'thresholds for a single individual' in table.xpath('string(caption)'):
            year = dated_year(match(r'In (20\d\d[–-]\d\d), you don', plain(docs['medLow'].xpath('//body')[0])))
            row = next(row for row in rows(table) if row[0] == 'All other taxpayers')
            put(data['medLow'], year, amounts(row[1])[0])

    for key in ['div293','contrib']:
        prose = ' '.join(plain(p) for p in docs[key].xpath('//p'))
        if key == 'div293':
            data[key] = [number(match(r'income and concessional super contributions total more than \$([\d,]+)', prose)),
                         percent(match(r'Division 293 tax is charged at ([\d.]+%)', prose))]
        else:
            data[key] = percent(match(r'Concessional contributions are taxed in your super fund at the rate of ([\d.]+%)', prose))

    for key in ['ppr','generalDuty']:
        table = next(t for t in tables[key] if rows(t)[0] == ['Dutiable value range','Rate'])
        steps = []
        for interval, rule in rows(table)[1:]:
            if 'does not apply' in rule and key == 'ppr':
                continue
            nums = amounts(rule)
            steps.append([None if 'More than' in interval else amounts(interval)[-1],
                          nums[0] if 'plus' in rule else 0, percent(rule), nums[-1] if 'in excess' in rule else 0])
        if len(steps)<2 or (key == 'generalDuty' and steps[-1][0] is not None):
            raise ValueError('Incomplete Victorian duty table')
        data[key] = steps
    for key, series in data.items():
        if not series or (isinstance(series, dict) and max(series) < (2025 if key in ('nzIncome','medLow') else 2026)):
            raise ValueError(f'Missing current data: {key}')
    return data


def main():
    def load(key):
        return html.fromstring(download(SOURCES[key]), parser=html.HTMLParser(encoding='utf-8'))
    with ThreadPoolExecutor(max_workers=4) as pool:
        docs = dict(zip(SOURCES, pool.map(load, SOURCES), strict=True))
    data = tax_tables(docs)
    # Retain earlier schedules when government pages roll over. New tables supersede old entries.
    prefix = 'export default '
    if OUTPUT.exists():
        previous = json.loads(OUTPUT.read_text().removeprefix(prefix).rstrip(';\n'))
        for key, series in data.items():
            if isinstance(series, dict):
                data[key] = {**previous['rules'][key], **{str(y): v for y, v in series.items()}}
    snapshot = {'checked': datetime.now(timezone.utc).date().isoformat(), 'sources': SOURCES, 'rules': data}
    content = prefix + json.dumps(snapshot, separators=(',', ':'), sort_keys=True) + ';\n'
    temp = OUTPUT.with_suffix('.tmp')
    temp.write_text(content)
    temp.replace(OUTPUT)


if __name__ == '__main__':
    main()
