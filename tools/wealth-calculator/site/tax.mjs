import snapshot from "./tax-data.mjs";

export { snapshot };
const { rules } = snapshot;

// A fiscal year is identified by its starting year. Extend the newest published
// rule into the projection. Dates before coverage use the earliest available rule.
function forYear(series, year) {
  const years = Object.keys(series);
  return series[years.filter((entry) => entry <= year).at(-1) ?? years[0]];
}
function scaled(bands, factor) {
  return bands.map(([limit, percent]) => [(limit ?? Infinity) * factor, percent / 100]);
}
function marginal(income, bands) {
  let previous = 0, total = 0;
  for (const [limit, rate] of bands) {
    total += Math.max(0, Math.min(income, limit) - previous) * rate;
    if (income <= limit) break;
    previous = limit;
  }
  return total;
}
// ATO resident low income tax offset (non-refundable); it cannot offset Medicare.
// https://www.ato.gov.au/individuals-and-families/income-deductions-offsets-and-records/tax-offsets/low-income-tax-offset
function lowIncomeTaxOffset(income) {
  if(income<=37500)return 700;
  if(income<=45000)return 700-(income-37500)*0.05;
  return Math.max(0,325-(income-45000)*0.015);
}
function tier(income, bands) {
  return bands.find(([limit]) => income <= limit)[1];
}
export function taxPolicy(p, month) {
  const year = p.start + 1 + Math.floor(month / 12);
  const nz = year - (month % 12 < 3 ? 1 : 0);
  const au = year - (month % 12 < 6 ? 1 : 0);
  const auto = p.officialTax === 1;
  const nzIndex = 1;
  const auIndex = auto ? 1 : (1 + p.auTaxIndex / 100) ** Math.floor(month / 12);
  const nzBands = forYear(rules.nzIncome, nz);
  const auBands = auto ? forYear(rules.auIncome, au) : [[18200,0],[45000,p.auLowTax],[135000,30],[190000,37],[null,45]];
  const esctBands = forYear(rules.esct, nz);
  const [accRate, accCap] = forYear(rules.acc, nz);
  const [divThreshold, divRate] = auto ? rules.div293 : [p.auDivThreshold*auIndex,p.auDivRate];
  return {
    nzIncome: gross => marginal(gross, scaled(nzBands,nzIndex)),
    acc: gross => Math.min(gross,accCap) * accRate / 100,
    esct: basis => tier(basis,scaled(esctBands,nzIndex)),
    auOrdinaryIncome: gross => marginal(gross,scaled(auBands,auIndex)),
    auIncome(gross, surchargeIncome = gross) {
      let health = gross * p.auMedicare / 100;
      let surcharge = gross * p.auMLS / 100;
      if (auto) {
        health = Math.min(gross * forYear(rules.medicare,au) / 100,
          Math.max(0, gross - forYear(rules.medLow,au)) * 0.1);
        surcharge = p.hospitalCover ? 0 : gross * tier(surchargeIncome,scaled(forYear(rules.mls,au),1));
      }
      const ordinary=marginal(gross,scaled(auBands,auIndex));
      return (auto ? Math.max(0,ordinary-lowIncomeTaxOffset(gross)) : ordinary) + health + surcharge;
    },
    // Employment-only relief (no itemised deductions assumed). WATO cannot
    // offset Medicare or create a refund; do not grant it on retirement income.
    auLabourRelief(taxable,surcharge,labour=taxable){
      const deduction=auto&&au>=2026?Math.min(1000,Math.max(0,labour)):0;
      const net=Math.max(0,taxable-deduction);
      const wato=auto&&au>=2027?Math.min(250,this.auOrdinaryIncome(Math.max(0,labour-deduction)),
        Math.max(0,this.auOrdinaryIncome(net)-lowIncomeTaxOffset(net))):0;
      return {deduction,wato,benefit:this.auIncome(taxable,surcharge)-this.auIncome(net,Math.max(0,surcharge-deduction))+wato};
    },
    nzFiscalYear: nz,
    auFiscalYear: au,
    nccCap: au >= 2026 ? 130000 : 120000,
    nccBalanceCap: au >= 2026 ? 2100000 : au >= 2025 ? 2000000 : 1900000,
    // Payday Super uses an annual maximum from July 2026, rounded down to the nearest $10.
    // Earlier financial years use separate quarterly maxima.
    sgBase: au >= 2026 ? Math.floor((auto ? forYear(rules.cap,au) : p.auCap * auIndex) / 1.2)*10 : au>=2025 ? 250000 : 260280,
    sgQuarterly: au < 2026,
    cap: auto ? forYear(rules.cap,au) : p.auCap * auIndex,
    contribRate: auto ? rules.contrib : p.auContribTax,
    divThreshold, divRate,
  };
}

export function stampDuty(price) {
  const step = [...rules.ppr, ...rules.generalDuty].find(([limit]) => price <= (limit ?? Infinity));
  const [, base, rate, excess] = step;
  return base + (price - excess) * rate / 100;
}

// IRD resident individual PIR: use the lower eligible rate in either preceding tax year.
export function prescribedRate(history) {
 return Math.min(28,...history.slice(-2).map(({taxable,pie})=>taxable<=15600&&taxable+pie<=53500?10.5:taxable<=53500&&taxable+pie<=78100?17.5:28));
}
export function nzInvestmentAssessment({peakCost,opening,returns,dividends,months}) {
 if(peakCost<=50000)return {method:"股息",income:Math.max(0,dividends)};
 const fdr=Math.max(0,opening)*0.05*months/12, cv=Math.max(0,returns);
 return {method:cv<fdr?"FIF CV":"FIF FDR",income:Math.min(fdr,cv)};
}
