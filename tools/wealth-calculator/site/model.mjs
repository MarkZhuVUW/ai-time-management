import { stampDuty, taxPolicy, prescribedRate, nzInvestmentAssessment } from "./tax.mjs";
import { investmentStep, division296, pensionTransferCap, pensionDrawRate } from "./investment.mjs";

// Buy and hold: no scheduled sales in Australian IBKR or Super.
export const longTermInvestmentAssumptions=Object.freeze({superRealization:0,ibkrRealization:0,shortGainShare:0});

// Four years from the modeled move is a scenario assumption, not a residency determination.
export const defaultAuCitizenshipMonths = 48;
export const defaultCurrentAge=30;
export const routeDefs = [
  { id: "A", name: "奥克兰持房自住", sale: null, au: false },
  {
    id: "B",
    name: "卖房 · 奥克兰租房",
    sale: "sellNZ",
    au: false,
  },
  {
    id: "C",
    name: "卖房 · 赴澳租房",
    sale: "sellAU",
    au: true,
  },
  {
    id: "D",
    name: "卖房 · 墨尔本买一室老公寓",
    sale: "sellAU",
    au: true,
    buyApartment: true,
  },
];
const retirementRoute = { id: "E", name: "财务自由 · 提前辞职", sale: "sellAU", au: true, earlyRetirement: true };

// The model begins at the end of p.start, so January of p.start+1 is month zero.
export function simulateRetirement(p) {
  const workYears=p.fiWorkYears??10, retirementYears=p.fiYears??30;
  const parameters={...p,years:workYears+retirementYears,fiYear:p.start+workYears+1};
  // One continuous simulation keeps the tax basis, loans, fiscal limits and investment history intact.
  const full=simulate(parameters,retirementRoute);
  const offset=workYears*12;
  const annual=full.annual.slice(workYears).map((row,i)=>({...row,year:i,calendarYear:p.start+workYears+i}));
  return {...full,fullAnnual:full.annual,fullMonths:full.months,annual,months:full.months.slice(offset),workYears,retirementYears,retirementStartYear:p.start+workYears+1,firstRetirementShortfall:full.firstRetirementShortfall===null?null:full.firstRetirementShortfall-offset};
}
export function retirementMonth(p) {
  return p.fiYear>0?Math.max(0,(p.fiYear-p.start-1)*12):Infinity;
}
// User scenario: rent grows 1% per year, received rent is 90% occupied. Wages use long-run nominal assumptions.
export const growth = Object.freeze({ nzWage: 3.39, auWage: 2.98, nzRent: 1, auRent: 1, occupancy: 0.9,
  holding: 3.5, nzLiving: 2, auLiving: 2.5 });
// NYU Stern, 1928–2025: USD 100 grew to 1,157,598.95 with dividends reinvested.
// Shared long-run CPI planning assumption for purchasing power and indexed CGT basis.
export const annualInflation = 2;
export const sp500HistoricalReturn = 100*((1157598.95/100)**(1/98)-1);
export const power = (r, y) => Math.pow(1 + r / 100, y);
function nzPay(p, y, policy) {
  const f = power(growth.nzWage, y),
    base = p.base * f,
    bonus = p.bonus * f,
    gross = base + bonus,
    t = policy.nzIncome(gross),
    acc = policy.acc(gross),
    eb = gross,
    pb = eb,
    k = (pb * p.ksEmp) / 100,
    ek = (eb * p.ksEmployer) / 100,
    // The rate is fixed for an April–March tax year using the previous tax
    // year's gross pay and employer contributions. Model wage rises occur in
    // January; before the simulation origin, use the initial salary estimate.
    previousFiscalStart=policy.nzFiscalYear-p.start-2,
    previousFiscalFactor=.75*power(growth.nzWage,Math.max(0,previousFiscalStart))+
      .25*power(growth.nzWage,Math.max(0,previousFiscalStart+1)),
    esct = policy.esct((p.base+p.bonus)*(1+p.ksEmployer/100)*previousFiscalFactor);
  return {
    gross,
    net: gross - t - acc - k + p.other * f,
    other: p.other * f,
    ks: k + ek * (1 - esct),
    au: 0,
    tax: t + acc,
    emp: k,
    employer: ek,
  };
}
export function auGross(p,month) {
  return (p.base+p.bonus)*power(growth.nzWage,Math.floor(p.move/12))*
    (1+p.auuplift/100)*power(growth.auWage,Math.floor((month-p.move-p.gap)/12))/p.fx;
}
function auPay(p, month, policy, fiscal, stopWork=Infinity, cashNeed=0) {
  const gross=auGross(p,month),grossNZ=gross*p.fx;
  const cap=policy.cap>0?(fiscal.ccTracker?.cap??policy.cap):Infinity;
  // Actual year-to-date SG base and CC headroom. Reserve projected employer
  // contributions through June before allowing any voluntary contributions.
  const sgBase=policy.sgBase||Infinity;
  const sgPeriod=policy.sgQuarterly?Math.floor(month/3):policy.auFiscalYear;
  const periodBase=policy.sgQuarterly?sgBase/4:sgBase;
  if(fiscal.sgPeriod!==sgPeriod){fiscal.sgPeriod=sgPeriod;fiscal.sgPeriodUsed=0;}
  const qualifying=Math.min(gross/12,Math.max(0,periodBase-fiscal.sgPeriodUsed));
  fiscal.sg+=qualifying;fiscal.sgPeriodUsed+=qualifying;
  const employer=qualifying*p.auEmployer/100*12;
  let reserve=0,remaining=Math.max(0,periodBase-fiscal.sgPeriodUsed),futureGross=0;
  const end=month+(5-month%12+12)%12;
  for(let next=month+1;next<=end&&next<stopWork;next++){
    const nextGross=auGross(p,next)/12;
    if(policy.sgQuarterly&&next%3===0)remaining=periodBase;
    futureGross+=nextGross;
    const earnings=Math.min(nextGross,remaining);
    remaining-=earnings;reserve+=earnings*p.auEmployer/100;
  }
  const room=Math.max(0,cap-fiscal.cc-employer/12-reserve);
  const monthsLeft=Math.max(1,Math.min(end,stopWork-1)-month+1);
  // Auto salary sacrifice spreads the actual remaining fiscal-year headroom
  // across the remaining paid months, even for a partial first/last work year.
  // Preserve a A$45k fiscal-year taxable wage floor for automatic contributions:
  // avoid sacrificing low-bracket income just to consume a cap; also avoid
  // forced portfolio withdrawals to fund recurring living costs.
  const projectedGross=fiscal.gross+gross/12+futureGross;
  const efficientRoom=Math.max(0,projectedGross-45000-fiscal.sacrifice);
  let sacrifice=p.auSacrifice===undefined
    ? Math.min(gross,room*12/monthsLeft,efficientRoom*12/monthsLeft)
    : Math.min(p.auSacrifice,gross,Math.max(0,cap-Math.min(gross,sgBase)*p.auEmployer/100),room*12);
  if(p.auSacrifice===undefined&&cashNeed>0){
    const net=x=>(gross-x-policy.auIncome(gross-x,gross))/12;
    if(net(sacrifice)<cashNeed){let lo=0,hi=sacrifice;for(let i=0;i<40;i++){const mid=(lo+hi)/2;if(net(mid)>=cashNeed)lo=mid;else hi=mid;}sacrifice=lo;}
  }
  fiscal.gross+=gross/12;fiscal.sacrifice+=sacrifice/12;
  const total=employer+sacrifice;
  const excessCC=Math.max(0,total/12-Math.max(0,cap-fiscal.cc))*12;
  fiscal.cc+=total/12;
  fiscal.ccTracker?.add(total/12);
  const taxable = gross - sacrifice;
  const incomeTax = policy.auIncome(taxable, gross) + Math.max(0, policy.auIncome(taxable + excessCC, gross + excessCC) - policy.auIncome(taxable, gross) - excessCC * policy.contribRate / 100);
  // Salary sacrifice shifts income into super. Division 293 tests the combined amount.
  const eligible = Math.max(0,total-excessCC), employerEligible=Math.max(0,employer-excessCC);
  const fundTax = total * policy.contribRate / 100;
  const wageTaxSaved = policy.auIncome(gross) - incomeTax;
  const netTaxSaved = wageTaxSaved - sacrifice * policy.contribRate / 100;
  return {
    taxable: (taxable + excessCC) * p.fx,
    surchargeIncome:(gross+excessCC)*p.fx,
    ccEligible:eligible*p.fx, employerEligible:employerEligible*p.fx,
    gross: grossNZ,
    net: (taxable - incomeTax) * p.fx,
    ks: 0,
    au: (total - fundTax) * p.fx,
    tax: incomeTax * p.fx,
    emp: sacrifice * p.fx,
    employer: employer * p.fx,
    sacrifice: sacrifice * p.fx,
    fundTax: fundTax * p.fx,
    wageTaxSaved: wageTaxSaved * p.fx,
    netTaxSaved: netTaxSaved * p.fx,
  };
}
// Division 293 is assessed on the actual income year's cumulative income and
// eligible concessional contributions, not each monthly annualised salary.
// Accrue incremental liability in the forecast; actual notices are later.
export function createDivision293Tracker(){
  let year=null,income=0,contributions=0,employer=0,paid=0,employerPaid=0,yearThreshold=0,yearRate=0;
  return {add(fiscalYear,taxable,eligible,employerEligible,threshold,rate){
    if(year!==fiscalYear){year=fiscalYear;income=contributions=employer=paid=employerPaid=0;yearThreshold=threshold;yearRate=rate;}
    income+=taxable;contributions+=eligible;employer+=employerEligible;
    const excess=Math.max(0,income+contributions-yearThreshold);
    const due=Math.min(contributions,excess)*yearRate/100;
    const employerDue=Math.min(employer,excess)*yearRate/100;
    const delta=Math.max(0,due-paid),employerDelta=Math.max(0,employerDue-employerPaid);
    paid=due;employerPaid=employerDue;
    return {delta,employerDelta,due};
  }};
}
// Historical general caps, by financial year starting 1 July. Before 2018–19 no carry-forward.
export function historicalCcCap(fy){return fy<2018?0:fy<2021?25000:fy<2024?27500:fy<2026?30000:32500;}
export function createCcTracker({seedHistory=true,enabled=true}={}){
 let year=null,general=0,used=0,carryUsed=0,eligible=false,cap=0;const pool=new Map();
 return {
  begin(fy,balance,ordinary){
   if(year===fy)return;
   if(year===null&&seedHistory&&enabled)for(let y=fy-5;y<fy;y++){const n=historicalCcCap(y);if(n>0)pool.set(y,n);}
   else if(year!==null&&enabled&&general>used)pool.set(year,general-used);
   for(const y of pool.keys())if(y<fy-5)pool.delete(y);
   year=fy;general=ordinary;used=0;carryUsed=0;eligible=enabled&&balance<500000;
   cap=general+(eligible?[...pool.values()].reduce((a,b)=>a+b,0):0);
  },
  add(amount){const excess=Math.max(0,used+amount-general)-Math.max(0,used-general);used+=amount;
   if(eligible){let left=excess;for(const y of [...pool.keys()].sort((a,b)=>a-b)){const taken=Math.min(left,pool.get(y));pool.set(y,pool.get(y)-taken);left-=taken;carryUsed+=taken;if(left<=1e-8)break;}}
  },
  get cap(){return cap;},get carryUsed(){return carryUsed;},get remaining(){return eligible?[...pool.values()].reduce((a,b)=>a+b,0):0;}
 };
}
// AUD NCC ledger: bring-forward triggers only when the ordinary annual cap is exceeded.
export function createNccTracker({bringForward=true}={}){
  let year=null,used=0,ordinary=0,limit=0,period=1,activeUntil=null,pool=0;
  return {
    begin(fy,balance,policy){
      if(year===fy)return;
      year=fy;used=0;ordinary=policy.nccCap;
      if(activeUntil!==null&&fy>activeUntil){activeUntil=null;pool=0;}
      const eligible=balance<policy.nccBalanceCap;
      if(activeUntil!==null){limit=eligible?pool:0;return;}
      period=eligible?(bringForward&&balance<policy.nccBalanceCap-2*ordinary?3:bringForward&&balance<policy.nccBalanceCap-ordinary?2:1):0;
      limit=ordinary*period;
    },
    remaining(){return Math.max(0,limit-used);},
    add(amount){
      if(!Number.isFinite(amount)||amount<0||amount>this.remaining()+1e-6)throw Error("NCC exceeds remaining cap");
      used+=amount;
      if(activeUntil!==null)pool=Math.max(0,pool-amount);
      else if(period>1&&used>ordinary+1e-7){activeUntil=year+period-1;pool=Math.max(0,limit-used);}
    },
    get activeUntil(){return activeUntil;},
    get used(){return used;}
  };
}
// Deliberately severe nominal RMB stress scenario, not an empirical forecast.
export const chinaStress = Object.freeze({first:-6,second:-3,late:0});
export function chinaStressValue(amount,year){return Math.max(0,amount??0)*power(chinaStress.first,Math.min(10,Math.max(0,year)))*power(chinaStress.second,Math.min(10,Math.max(0,year-10)));}
export function simulate(p, r, { stockRate = p.return ?? sp500HistoricalReturn } = {}) {
  const isE=r.id==='E';
  const baseRoute=isE?routeDefs[Math.min(3,Math.max(0,p.fiRoute??2))]??routeDefs[2]:r;
  const stopWork=isE?retirementMonth(p):Infinity;
  if(isE)r={...baseRoute,...r,sale:baseRoute.sale,au:baseRoute.au,buyApartment:baseRoute.buyApartment??false,name:`财务自由 · 基于 ${baseRoute.id}`,baseRoute:baseRoute.id};
  let firstRetirementShortfall=null;
  const chinaInitial=Math.max(0,p.chinaAsset??0), chinaSellYear=p.chinaSellYear??0;
  let china=chinaInitial/p.rmbfx, chinaSale=null;
  const superDividendYield = p.superDividendYield ?? p.dividendYield;
  const pensionRate = p.pensionReturn ?? sp500HistoricalReturn;
  const pensionMonthlyFactor = (1+pensionRate/100)**(1/12);
  const inflation=p.inflation??annualInflation;
  let cumGrossReturn=0;
  const buyMonth = Math.max(p.move, p.sellAU) + p.aptWait;
  let purchase = null, housingCash = 0, purchaseFundingGap = 0;
  let cumulativeNetTaxSaved = 0, cumInvestmentTax = 0, cumNcc = 0;
  let nccYear = null, nzYear = null, nzOpening = 0;
  const nccTracker=createNccTracker({bringForward:p.auNcc===undefined});
  const nccRoom=()=>nccTracker.remaining()*p.fx;
  const div293Tracker=createDivision293Tracker();
  const auFiscal={sg:0,cc:0,gross:0,sacrifice:0,ccTracker:createCcTracker({seedHistory:p.ausuper===0,enabled:p.auSacrifice===undefined})};
  let nzPeakCost=0,nzReturns=0,nzDividends=0,nzMonths=0,nzPaid=0,nzAssessable=0,nzWages=0,nzPie=0,nzMethod="股息";
  const prior={taxable:p.base+p.bonus+(p.stock+p.cash>50000?(p.stock+p.cash)*0.05:(p.stock+p.cash)*p.dividendYield/100),pie:p.ks*0.05};
  const nzHistory=[prior,prior];
  let stockBasis = p.stock + p.cash, auBasis = p.ausuper * p.fx, lastAbroad = false, lastAuTaxable = false;
  // Legacy direct-engine overrides retained for regression comparisons only.
  const citizenshipMonth=p.move+(p.auTemporary===1?Infinity:p.auTemporary===0?0:(p.auCitizenshipMonths??defaultAuCitizenshipMonths));
  let stockDeferred = 0, auDeferred = 0, stockOldGain = 0, stockTaxYear = null;
  let superEarnings = 0, superStartBalance = p.ausuper * p.fx, kiwiOverflow = 0;
  let pensionBalance=0,pensionStarted=false,pensionMinimum=0,nzSourceInAu=0;

  let stock = p.stock + p.cash,
    ks = p.ks,
    au = p.ausuper * p.fx,
    home = p.home,
    debt = p.loan,
    short = 0,
    cleared = debt <= 0 ? 0 : null,
    sale = null,
    annual = [],
    months = [],
    cumInterest = 0,
    cumPrincipal = 0,
    cumDca = 0,
    moveDone = false,
    held = true;
  // NZ-source principal is preserved until 65; host earnings are AU-sourced.
  const ageAt=month=>(p.currentAge??defaultCurrentAge)+Math.floor(month/12);
  const unlockedPensionAt=month=>{
    const age=ageAt(month);
    if(age>=65)return au+ks;
    return age>=60&&month>=stopWork?Math.max(0,au-nzSourceInAu):0;
  };
  let init = {
    year: 0,
    stock,
    ks,
    au,
    home,
    debt,
    short,
    china, chinaProceeds:0, chinaSold:0, chinaTransfer:0,
    auTaxable:0, auTaxBasisReset:0,
    auAccumulation:au,auPension:0,auLockedNZ:0,kiwiPension:0,superPension:0,dividendCash:0,
    total: stock + ks + au + home + china - debt,
    liquid:stock+unlockedPensionAt(0)-short, housingCash:0, purchaseFundingGap:0, cumInvestmentTax:0, cumNcc:0,
    cumGrossReturn,
    cumInterest: 0,
    cumPrincipal: 0,
    cumDca: 0,
  };
  annual.push(init);
  for (let m = 0; m < Math.round(p.years * 12); m++) {
    const y = Math.floor(m / 12),
      abroad = r.au && m >= p.move,
      saleNow = held && r.sale !== null && m >= p[r.sale];
    const policy = taxPolicy(p, m);
    if (nzYear !== policy.nzFiscalYear) {
      if(nzMonths>0) nzHistory.push({taxable:(nzWages+nzAssessable)*12/nzMonths,pie:nzPie*12/nzMonths});
      nzYear=policy.nzFiscalYear;nzOpening=stock;nzPeakCost=stockBasis;nzReturns=0;nzDividends=0;nzMonths=0;nzPaid=0;nzAssessable=0;nzWages=0;nzPie=0;
    }
    if (nccYear !== policy.auFiscalYear) { nccYear = policy.auFiscalYear; auFiscal.sg=0;auFiscal.sgPeriod=null;auFiscal.sgPeriodUsed=0;auFiscal.cc=0;auFiscal.gross=0;auFiscal.sacrifice=0;auFiscal.relief=0;auFiscal.baseline=0;auFiscal.deduction=0;auFiscal.excess=0;auFiscal.ccTracker.begin(policy.auFiscalYear,au/p.fx,policy.cap);nccTracker.begin(policy.auFiscalYear,au/p.fx,policy); superStartBalance = au; superEarnings = 0; }
    const auTaxable=abroad && m>=citizenshipMonth;
    const auTaxBasisReset=auTaxable&&!lastAuTaxable?stock:0;
    // Deemed acquisition at market value when temporary residency ceases (non-TAP shares).
    // Reset before this month’s sales, additions and returns; exempt gains/losses never carry over.
    if ((abroad && !lastAbroad) || (auTaxable&&!lastAuTaxable)) { stockBasis = stock; stockDeferred = 0; stockOldGain = 0; stockTaxYear=null; }
    lastAbroad = abroad; lastAuTaxable=auTaxable;
    let special = 0, newStock = 0, housingFeesFunded = 0, settlementShortfall = 0;
    const price = r.buyApartment ? p.aptPrice * p.fx : 0;
    const equity = r.buyApartment ? price * p.aptDeposit / 100 : 0;
    const duty = r.buyApartment ? (p.aptDutyOverride < 0 ? stampDuty(p.aptPrice) : p.aptDutyOverride) * p.fx : 0;
    const fees = r.buyApartment ? duty + p.aptFees * p.fx : 0;
    if (saleNow) {
      const proceeds = home - debt - p.saleFixed - (home * p.salePct) / 100;
      sale = { month: m, proceeds, home, debt };
      // Only cash received on sale can be earmarked for the AU apartment. Never liquidate shares for it.
      housingCash = r.buyApartment ? Math.min(Math.max(0,proceeds),equity+fees) : 0;
      if(r.au && proceeds<0) {settlementShortfall=-proceeds;special+=settlementShortfall;}
      else { stock += proceeds-housingCash; newStock += Math.max(0,proceeds-housingCash); }
      home = 0;
      debt = 0;
      held = false;
    }
    let purchaseEquity = 0;
    if (r.buyApartment && m === buyMonth) {
      const due=equity+fees;
      purchaseFundingGap=Math.max(0,due-housingCash);
      if(purchaseFundingGap<1e-7){
        purchaseFundingGap=0;
        purchaseEquity=equity;
        special+=fees;
        housingFeesFunded=fees;
        housingCash=Math.max(0,housingCash-due);
        home=price;
        debt=price-equity;
        purchase={month:m,price,duty,loan:debt,cleared:null};
      } else {
        // The purchase is not made; return unused cash to the DCA portfolio.
        stock+=housingCash;
        newStock+=housingCash;
        housingCash=0;
      }
    }
    let kiwiToSuper = 0;
    if (abroad && !moveDone) {
      moveDone = true;
      special += p.relocate * p.fx;
      kiwiToSuper = ks;
      // The user requests full transfer; if annual NCC is insufficient, defer the whole transfer until eligible.
      if (ks <= nccRoom()) { au += ks; auBasis += ks; nzSourceInAu += ks; nccTracker.add(ks/p.fx); ks = 0; }
      else { kiwiToSuper = 0; kiwiOverflow = ks; }
    }
    if (abroad && moveDone && ks > 0 && ks <= nccRoom()) { kiwiToSuper = ks; au += ks; auBasis += ks; nzSourceInAu += ks; nccTracker.add(ks/p.fx); ks = 0; kiwiOverflow = 0; }
    const retired=m>=stopWork;
    const age=ageAt(m);
    if(age>=65)nzSourceInAu=0;
    const eligibleAu=Math.max(0,au-nzSourceInAu);
    const startPension=!pensionStarted&&eligibleAu>0&&retired&&age>=60;
    if(startPension){
      pensionStarted=true;
      pensionBalance=Math.min(eligibleAu,pensionTransferCap(policy.auFiscalYear,p.fx,inflation));
      auBasis*=Math.max(0,1-pensionBalance/au);
    }
    if(startPension||m%12===6){
      pensionMinimum=pensionBalance*pensionDrawRate(age)/12;
      if(startPension&&m%12===5)pensionMinimum=0;
    }
    const accumulationStart=au-pensionBalance;
    const pensionDividend=pensionBalance*superDividendYield/100/12;
    const pensionGross=pensionBalance*(pensionMonthlyFactor-1);
    pensionBalance*=pensionMonthlyFactor;
    let superPension=Math.min(pensionBalance,pensionMinimum);
    pensionBalance-=superPension;
    const sr=investmentStep({balance:Math.max(0,accumulationStart),basis:auBasis,oldGain:0,rate:pensionRate,dividend:superDividendYield,turnover:0,inflation:0,reform:false,previousReform:false});
    const dividendTax=p.investmentTax?sr.dividends*.15:0;
    // Fund the dividend tax within accumulation by a proportional disposal.
    // Include the additional long-term CGT generated by that disposal, without
    // withdrawing from (or using) anyone's preserved retirement balance for living costs.
    const taxGainRatio=sr.balance>0?(sr.balance-sr.basis)/sr.balance:0;
    const taxSale=Math.min(Math.max(0,sr.balance),dividendTax>0&&auDeferred+dividendTax*taxGainRatio>0?
      (dividendTax+.10*auDeferred)/(1-.10*taxGainRatio):dividendTax);
    const taxSaleGain=taxSale*taxGainRatio;
    const taxRealizedGain=dividendTax>0?Math.max(0,auDeferred+taxSaleGain):0;
    const taxSaleCgt=taxRealizedGain*.10;
    if(dividendTax>0)auDeferred=Math.min(0,auDeferred+taxSaleGain);
    const accCash=Math.max(0,sr.balance-taxSale), accBasis=sr.balance>0?sr.basis*accCash/sr.balance:0;
    const gainRatio=accCash>0?(accCash-accBasis)/accCash:0;
    const gainTaxFor=gross=>p.investmentTax?Math.max(0,auDeferred+gross*gainRatio)*.10:0;
    const availableAcc=Math.max(0,accCash-nzSourceInAu);
    const availableSuper=pensionStarted&&retired?pensionBalance+Math.max(0,availableAcc-gainTaxFor(availableAcc)):0;
    const noWork = retired || (abroad && m < p.move + p.gap);
    const gift =
      m < 20 * 12
        ? p.gift / p.rmbfx / 12
        : 0;
    const rent = held && !abroad ? p.rentIn * 52 * growth.occupancy / 12 * power(growth.nzRent, y) : 0;
    const holding = purchase ? (p.aptOC + p.aptHolding) * p.fx
      : held ? (p.holdingCost ?? (p.rates + p.insurance + p.repair)) : 0;
    const propertyCost = holding * power(growth.holding, y) / 12;
    const ownRent = purchase ? 0 : abroad
      ? ((p.auRent * 52) / 12) * p.fx * power(growth.auRent, y)
      : held
        ? 0
        : ((p.nzRent * 52) / 12) * power(growth.nzRent, y);
    // Retirement spending is a common NZD-equivalent non-housing budget in today's purchasing power.
    const life = retired ? (p.fiLife??(abroad?p.auLife*p.fx:p.nzLife))*power(inflation,y) : (abroad ? p.auLife * p.fx : p.nzLife) * power(inflation+(abroad?growth.auLiving:growth.nzLiving)-annualInflation, y);
    let mortgage = 0,
      interest = 0,
      principal = 0,
      extra = 0; // Legacy monthly output; no additional repayments in this model.
    if (held || purchase) {
      home *= power(purchase ? p.aptGrowth : p.housegrowth, 1 / 12);
      const frequency = purchase ? p.aptFreq : p.freq;
      const payment = purchase ? p.aptPay * p.fx : p.pay;
      const rate = purchase ? p.aptRate : p.rate;
      const elapsed = purchase ? m - purchase.month : m;
      const first = Math.floor(elapsed * frequency / 12);
      const end = Math.floor((elapsed + 1) * frequency / 12);
      for (let period = first; period < end && debt > 0; period++) {
        const charge = debt * rate / 100 / frequency;
        const paid = Math.min(payment, debt + charge);
        interest += charge;
        principal += paid - charge;
        mortgage += paid;
        debt = Math.max(0, debt + charge - paid);
        if (debt < 1e-7) {
          debt = 0;
          if (purchase) purchase.cleared = purchase.month / 12 + (period + 1) / frequency;
          else cleared = (period + 1) / frequency;
        }
      }
    }
    if(r.au){
      // Only fresh cash may settle previous unpaid costs, never existing shares.
      const cover=Math.min(short,newStock);
      short-=cover;stock-=cover;newStock-=cover;
    } else if (stock < 0) {
      short += -stock;
      stock = 0;
    } else if (short > 0) {
      const used = Math.min(stock, short);
      short -= used;
      stock -= used;
      newStock=Math.max(0,newStock-used);
    }
    const pay = noWork
      ? {
          gross: 0,
          net: 0,
          ks: 0,
          au: 0,
          tax: 0,
          emp: 0,
          employer: 0,
        }
      : abroad
        ? auPay(p, m, policy, auFiscal,stopWork,Math.max(0,propertyCost+ownRent+life+mortgage+special-housingFeesFunded+short-gift-rent)/p.fx)
        : nzPay(p, y, policy);
    // Accrue actual Australian fiscal-year employment relief against the
    // existing monthly withholding estimate. Never claim standard deductions
    // or WATO for passive income. Keep the ordinary/pay-sacrifice comparison
    // consistent and apply the deduction to Division 293 assessable income.
    let labourDeductionDelta=0;
    if(abroad&&!noWork&&p.officialTax===1){
      const gross=auFiscal.gross,labour=gross-auFiscal.sacrifice;
      auFiscal.excess+=Math.max(0,(pay.taxable??0)/p.fx-(pay.gross-pay.sacrifice)/p.fx)/12;
      const relief=policy.auLabourRelief(labour+auFiscal.excess,gross+auFiscal.excess,labour);
      const baseline=policy.auLabourRelief(gross,gross).benefit;
      const credit=(relief.benefit-auFiscal.relief)*p.fx*12;
      const saved=credit-(baseline-auFiscal.baseline)*p.fx*12;
      labourDeductionDelta=relief.deduction-auFiscal.deduction;
      auFiscal.relief=relief.benefit;auFiscal.baseline=baseline;auFiscal.deduction=relief.deduction;
      pay.net+=credit;pay.tax-=credit;
      pay.wageTaxSaved=(pay.wageTaxSaved??0)+saved;pay.netTaxSaved=(pay.netTaxSaved??0)+saved;
    }
    const nzPir=abroad?28:prescribedRate(nzHistory);
    const nzPieIncome=ks*0.05/12;
    if(!abroad) nzPie+=nzPieIncome;
    const nzPensionTax=p.investmentTax?nzPieIncome*nzPir/100:0;
    const kiwiAfterGrowth=Math.max(0,ks*pensionMonthlyFactor+pay.ks/12-nzPensionTax);
    const availableKiwi=retired&&age>=65?kiwiAfterGrowth:0;
    // Scenario assumption: no taxable rental income. Rental receipts enter cash flow net of vacancy.
    let dca =
      pay.net / 12 +
      gift +
      rent + superPension -
      propertyCost -
      ownRent -
      life -
      mortgage -
      extra -
      special + housingFeesFunded;
    // New money is principal, never capital gain. Withdrawals realize a proportional share of embedded gains.
    stockBasis += newStock;
    if(!abroad) nzPeakCost=Math.max(nzPeakCost,stockBasis);
    // The NZ-only paths retain their existing treatment of a negative property settlement.
    const settlementSale=!r.au&&saleNow?Math.max(0,-sale.proceeds):0;
    const preWithdrawalValue=Math.max(0,stock+settlementSale);
    const saleFraction=preWithdrawalValue>0?Math.min(1,settlementSale/preWithdrawalValue):0;
    stockBasis*=1-saleFraction;
    stockOldGain*=1-saleFraction;
    const stockReturn = investmentStep({balance:stock,basis:stockBasis,oldGain:stockOldGain,rate:stockRate,dividend:p.dividendYield,turnover:0,inflation, reform:abroad && policy.auFiscalYear>=2027, previousReform:stockTaxYear>=2027,reinvestDividends:!retired});
    stockTaxYear = abroad ? policy.auFiscalYear : null;
    const dividendCash=retired?stockReturn.dividends:0;
    dca+=dividendCash;
    const stockGrowth=stockReturn.balance-stock;
    if(!abroad){nzReturns+=stockGrowth+dividendCash;nzDividends+=stockReturn.dividends;nzMonths++;nzWages+=pay.gross/12;} // Rental receipts excluded from taxable income by scenario assumption.
    stock = stockReturn.balance; stockBasis = stockReturn.basis; stockOldGain = stockReturn.oldGain;
    // Tax is funded by cash surplus first. A withdrawal only occurs for the actual net deficit.
    // Solve the small tax-on-tax feedback from necessary AU share sales before changing basis.
    const preInvestmentTaxCash=dca;
    // Working AU routes never liquidate shares for living, housing or other
    // deficit spending. Only tax not covered by positive cash flow may be funded
    // by selling shares; retirement still covers the full net cash deficit.
    const cashSaleForTax=tax=>retired?Math.max(0,tax-preInvestmentTaxCash-availableSuper-availableKiwi):
      Math.max(0,tax-Math.max(0,preInvestmentTaxCash));
    let ibkrTax=0, balanceDiv293=0, auInvestmentIncome=0;
    if(p.investmentTax) {
      if(!abroad) {
        nzPeakCost=Math.max(nzPeakCost,stockBasis); // only acquired holdings, not uninvested pre-tax cash
        const assessment=nzInvestmentAssessment({peakCost:nzPeakCost,opening:nzOpening,returns:nzReturns,dividends:nzDividends,months:nzMonths});
        nzMethod=assessment.method;nzAssessable=assessment.income;
        const wage=nzWages*12/nzMonths, assessed=nzAssessable*12/nzMonths;
        const target=(policy.nzIncome(wage+assessed)-policy.nzIncome(wage))*nzMonths/12;
        ibkrTax=target-nzPaid;nzPaid=target;
      }
      else if(auTaxable) {
        const wage=(pay.taxable??pay.gross)/p.fx, surcharge=(pay.surchargeIncome??pay.gross)/p.fx;
        const dividend=stockReturn.dividends/p.fx*12;
        const calc=tax=>{
          const fraction=stock>0?Math.min(1,cashSaleForTax(tax)/stock):0;
          const realized=(stock-stockBasis+stockOldGain)*fraction;
          const old=stockOldGain*fraction;
          const gain=Math.max(0,stockDeferred+realized),older=Math.min(gain,Math.max(0,old));
          const indexed=policy.auFiscalYear>=2027?Math.max(0,gain-older):0;
          const assessable=policy.auFiscalYear>=2027?older*0.5+indexed:gain*0.5;
          const cg=assessable/p.fx*12;
          const divTax=policy.auIncome(wage+dividend,surcharge+dividend)-policy.auIncome(wage,surcharge);
          // The minimum CGT is an income-tax floor, not a floor on the combined gain and dividend tax.
          const oldCg=(assessable-indexed)/p.fx*12, newCg=indexed/p.fx*12;
          const afterDiv=wage+dividend, afterOld=afterDiv+oldCg;
          const oldTax=policy.auIncome(afterOld,surcharge+dividend+oldCg)-policy.auIncome(afterDiv,surcharge+dividend);
          const indexedIncomeTax=policy.auOrdinaryIncome(afterOld+newCg)-policy.auOrdinaryIncome(afterOld);
          const indexedOtherTax=policy.auIncome(afterOld+newCg,surcharge+dividend+cg)-policy.auIncome(afterOld,surcharge+dividend+oldCg)-indexedIncomeTax;
          const gainTax=oldTax+Math.max(indexedIncomeTax,newCg*0.3)+indexedOtherTax;
          return {tax:Math.max(0,(divTax+gainTax)/12*p.fx),realized,gain,annualIncome:dividend+cg};
        };
        for(let iteration=0;iteration<40;iteration++){const next=calc(ibkrTax).tax;if(Math.abs(next-ibkrTax)<1e-8){ibkrTax=next;break;}ibkrTax=next;}
        const outcome=calc(ibkrTax);
        stockDeferred+=outcome.realized-outcome.gain;
        auInvestmentIncome=outcome.annualIncome;
      }
    }
    if(abroad){
      const assessed=div293Tracker.add(policy.auFiscalYear,((pay.taxable??0)/p.fx+auInvestmentIncome)/12-labourDeductionDelta,
        (pay.ccEligible??0)/p.fx/12,(pay.employerEligible??0)/p.fx/12,policy.divThreshold,policy.divRate);
      // The model funds this tax from super. Deduct from this month's fresh
      // contribution first, then the existing balance, including after work stops.
      const due=assessed.delta*p.fx, fundedFromContribution=Math.min(pay.au/12,due);
      pay.au-=fundedFromContribution*12;
      pay.division293=fundedFromContribution*12;
      balanceDiv293=due-fundedFromContribution;
      pay.netTaxSaved=(pay.netTaxSaved??0)-(assessed.delta-assessed.employerDelta)*p.fx*12;
    }
    dca -= ibkrTax;
    let accDraw=0,accDrawTax=0,accGain=0;
    if(retired&&pensionStarted&&dca<0){
      const extra=Math.min(pensionBalance,-dca);
      pensionBalance-=extra;superPension+=extra;dca+=extra;
      // Excess remains taxable inside accumulation; draw only when exempt pension cash is exhausted.
      const need=Math.max(0,-dca);
      if(need>0&&availableAcc>0){
        let lo=0,hi=availableAcc;
        if(hi-gainTaxFor(hi)>need){
          for(let i=0;i<45;i++){const mid=(lo+hi)/2;if(mid-gainTaxFor(mid)<need)lo=mid;else hi=mid;}
        }
        accDraw=hi;accDrawTax=gainTaxFor(accDraw);accGain=accDraw*gainRatio;
        const net=accDraw-accDrawTax;
        superPension+=net;dca+=net;
      }
    }
    const kiwiPension=Math.min(availableKiwi,Math.max(0,-dca));
    dca+=kiwiPension;
    const ncc = abroad && !retired ? Math.min(Math.max(0,dca-short),(p.auNcc===undefined?Infinity:Math.max(0,p.auNcc)*p.fx/12),nccRoom()) : 0;
    nccTracker.add(ncc/p.fx); cumNcc += ncc;
    dca -= ncc;
    const beforeFlow = stock;
    const cashNeed = Math.max(0,-dca);
    const withdrawal = Math.min(Math.max(0,beforeFlow),!r.au||retired?cashNeed:Math.min(cashNeed,cashSaleForTax(ibkrTax)));
    if(withdrawal>0&&beforeFlow>0){
      const fraction=withdrawal/beforeFlow;
      stockBasis*=1-fraction;stockOldGain*=1-fraction;
    }
    if(r.au){
      // Working portfolio sales are tax-only; past deficits are settled with fresh cash.
      if(cashNeed>0){
        stock-=withdrawal;
        short+=cashNeed-withdrawal;
      } else {
        const arrearsCovered=Math.min(short,dca);
        short-=arrearsCovered;
        stock+=dca-arrearsCovered;
        stockBasis+=dca-arrearsCovered;
      }
    } else {
      stock+=dca;
      if(dca>0)stockBasis+=Math.max(0,dca-short);
      if(stock<0){short-=stock;stock=0;}
      else if(short>0){const used=Math.min(stock,short);short-=used;stock-=used;}
    }
    if(stock<=0){stockBasis=0;stockOldGain=0;}
    if(!abroad){
      const rotation=1/48;
      // The pre-move NZ FIF cost-basis approximation remains unchanged.
      stockBasis=stockBasis*(1-rotation)+stock*rotation;
      nzPeakCost=Math.max(nzPeakCost,stockBasis);
    }
    if(retired&&short>1e-7&&firstRetirementShortfall===null)firstRetirementShortfall=m;
    cumGrossReturn+=stockGrowth+dividendCash+pensionGross+(sr.balance-accumulationStart)+ks*(pensionMonthlyFactor-1);
    ks=kiwiAfterGrowth-kiwiPension;
    const superGain=Math.max(0,auDeferred+accGain);
    auDeferred=Math.min(0,auDeferred+accGain);
    const superTax=dividendTax+taxSaleCgt+accDrawTax;
    superEarnings+=Math.max(0,sr.dividends+taxRealizedGain+superGain-superTax+pensionDividend);
    au=Math.max(0,accCash-accDraw+pensionBalance+pay.au/12+ncc-balanceDiv293);
    pensionBalance=Math.min(au,pensionBalance);
    auBasis=accBasis*(accCash>0?Math.max(0,1-(accDraw+balanceDiv293)/accCash):0)+pay.au/12+ncc;
    const div296 = p.investmentTax && policy.auFiscalYear>=2026 && m%12===5 ? division296(superEarnings,superStartBalance,au,p.fx,policy.auFiscalYear,inflation) : 0;
    auBasis *= au>0?Math.max(0,1-div296/au):0; au=Math.max(0,au-div296);
    pensionBalance=Math.min(au,pensionBalance);
    nzSourceInAu=Math.min(nzSourceInAu,Math.max(0,au-pensionBalance));
    cumInvestmentTax += ibkrTax+nzPensionTax+superTax+div296;
    cumInterest += interest;
    cumPrincipal += principal;
    const invested = stock - beforeFlow; // excludes cash used to repay an unfunded deficit
    cumDca += invested;
    cumulativeNetTaxSaved += (pay.netTaxSaved ?? 0) / 12;
    // China property remains illiquid until end-of-year settlement. Proceeds are new cost basis,
    // not investment income; no pre-sale appreciation is counted as stock return.
    let chinaTransfer=0;
    if(!chinaSale && chinaInitial>0){
      china=chinaStressValue(chinaInitial,(m+1)/12)/p.rmbfx;
      if(chinaSellYear>0 && m+1===chinaSellYear*12){
        chinaTransfer=china; chinaSale={year:chinaSellYear,proceeds:china,proceedsRmb:china*p.rmbfx}; china=0;
        const cover=Math.min(short,chinaTransfer); short-=cover; stock+=chinaTransfer-cover; stockBasis+=chinaTransfer-cover;
      }
    }
    const row = {
      china, chinaProceeds:chinaSale?.proceeds??0, chinaSold:chinaSale?1:0, chinaTransfer,
      auTaxable:auTaxable?1:0, auTaxBasisReset,
      cumulativeNetTaxSaved, kiwiToSuper, kiwiOverflow,
      nzPir, nzMethod:abroad?"—":nzMethod, ibkrTax, nzPensionTax, superTax, div296, ncc, nccRemaining:nccTracker.remaining(), nccBringForwardUntil:nccTracker.activeUntil??0, nccFiscalUsed:nccTracker.used, cumInvestmentTax, cumNcc,
      liquid:stock+housingCash+unlockedPensionAt(m+1)-short,
      housingCash, purchaseFundingGap,
      year: (m + 1) / 12,
      stock,
      ks,
      au,
      home,
      debt,
      short,
      total: stock + housingCash + ks + au + home + china - debt - short,
      retired:retired?1:0,
      withdrawal, preInvestmentTaxCash, superTaxSale:taxSale, dividendCash, kiwiPension, superPension, auLockedNZ:nzSourceInAu, auPension:pensionBalance, auAccumulation:Math.max(0,au-pensionBalance),
      dca: invested,
      stockGrowth,cumGrossReturn,
      surplus: dca-housingFeesFunded+settlementShortfall,
      mortgage,
      interest,
      principal,
      extra,
      rent,
      propertyCost,
      ownRent,
      life,
      gift,
      gross: pay.gross / 12,
      net: pay.net / 12,
      otherIncome: (pay.other ?? 0) / 12,
      tax: pay.tax / 12,
      sacrifice: (pay.sacrifice ?? 0) / 12,
      fundTax: (pay.fundTax ?? 0) / 12,
      division293: (pay.division293 ?? 0) / 12 + balanceDiv293,
      wageTaxSaved: (pay.wageTaxSaved ?? 0) / 12,
      netTaxSaved: (pay.netTaxSaved ?? 0) / 12,
      superIn: (pay.ks + pay.au) / 12 + ncc,
      // Cash-flow audit components: actual fresh contributions and household
      // spending, excluding asset-to-asset purchases already paid from sale cash.
      kiwiIn: pay.ks / 12, auIn: pay.au / 12 + ncc,
      cashSpecial: special - housingFeesFunded, cashShort: invested - dca,
      employer: pay.employer / 12,
      employee: pay.emp / 12,
      ccUsed:auFiscal.cc, ccFiscalCap:auFiscal.ccTracker.cap, ccCarryUsed:auFiscal.ccTracker.carryUsed, ccCarryRemaining:auFiscal.ccTracker.remaining,
      sgUsed:auFiscal.sg,
      cumInterest,
      cumPrincipal,
      cumDca,
      special,
      purchaseEquity,
    };
    months.push(row);
    if ((m + 1) % 12 === 0)
      annual.push({
        ...row,
        annualWithdrawal: months.slice(-12).reduce((sum,row)=>sum+row.withdrawal,0),
        avgDca: months.slice(-12).reduce((a, x) => a + x.dca, 0) / 12,
        avgMortgage:
          months.slice(-12).reduce((a, x) => a + x.mortgage + x.extra, 0) / 12,
        annualSacrifice: months.slice(-12).reduce((sum, row) => sum + row.sacrifice, 0),
        annualNetTaxSaved: months.slice(-12).reduce((total, row) => total + row.netTaxSaved, 0),
        annualInterest: months.slice(-12).reduce((a, x) => a + x.interest, 0),
        annualPrincipal: months.slice(-12).reduce((a, x) => a + x.principal, 0),
        annualSuperIn: months.slice(-12).reduce((a, x) => a + x.superIn, 0),
      });
  }
  return { ...r, annual, months, cleared, sale, purchase, purchaseFundingGap, chinaSale, moveMonth:r.au?p.move:null,citizenshipMonth:r.au&&Number.isFinite(citizenshipMonth)?citizenshipMonth:null, retirementMonth:Number.isFinite(stopWork)?stopWork:null, firstRetirementShortfall };
}

/** Static input ceilings reference route C's first working year; monthly simulation
 * independently enforces actual cash availability and each fiscal year's legal caps. */
export function contributionLimits(p) {
  const month=p.move+p.gap;
  if(month>=p.years*12) return {cc:0,ncc:0,employer:0,nccLegal:0,available:0,year:null,gross:0,ccReason:'no-work',nccReason:'no-work'};
  const policy=taxPolicy(p,month);
  const horizon=Math.ceil((month+12)/12);
  const base={...p,years:horizon,auSacrifice:0,auNcc:0};
  const first=simulate(base,routeDefs[2]).months[month];
  const employer=first.employer*12/p.fx, gross=first.gross*12/p.fx;
  const cc=Math.max(0,Math.floor(Math.min(gross,policy.cap>0?policy.cap-employer:gross)));
  const selected=Math.max(0,Math.min(p.auSacrifice,cc));
  const rows=simulate({...base,auSacrifice:selected},routeDefs[2]).months;
  const available=Math.max(0,rows.slice(month,month+12).reduce((sum,x)=>sum+Math.max(0,x.surplus-x.short),0)/p.fx);
  const nccLegal=Math.max(0,rows[month].nccRemaining);
  return {cc,ncc:Math.floor(Math.min(nccLegal,available)),employer,nccLegal,available,gross,year:policy.auFiscalYear,cap:policy.cap,ccReason:policy.cap>0&&policy.cap-employer<=gross?'cc-cap':'salary',nccReason:nccLegal<=available?'ncc-cap':'cash'};
}

/** A/B exact nominal net-wealth bridge. Positive differences favor selling (B). */
export function compareAuckland(a,b,year) {
  const count=year*12;
  const summary=r=>{
    const rows=r.months.slice(0,count), end=r.annual[year];
    const sum=key=>rows.reduce((n,x)=>n+x[key],0);
    const sale=r.sale&&r.sale.month<count?r.sale.proceeds:0;
    const surplus=sum("surplus");
    const housing=sum("rent")-sum("ownRent")-sum("propertyCost")-sum("mortgage")-sum("extra");
    return {sale,chinaTransfer:sum("chinaTransfer"),china:end.china,housing,investmentTax:sum("ibkrTax"),surplus,
      netStock:end.stock-end.short, equity:end.home-end.debt, pension:end.ks+end.au,
      growth:sum("stockGrowth"),total:end.total,
      rentalIncome:sum("rent"),rentPaid:sum("ownRent"),holding:sum("propertyCost"),
      mortgage:sum("mortgage")+sum("extra"),interest:sum("interest"),monthlyDca:end.avgDca??0,
      cleared:r.cleared!=null&&r.cleared<=year?r.cleared:null};
  };
  const A=summary(a),B=summary(b), delta=k=>B[k]-A[k];
  const bridge={sale:delta("sale"),china:delta("chinaTransfer")+delta("china"),housing:delta("housing"),investmentTax:-delta("investmentTax"),
    otherCash:delta("surplus")-delta("housing")+delta("investmentTax"),growth:delta("growth"),
    equity:delta("equity"),pension:delta("pension")};
  return {A,B,bridge,total:delta("total")};
}
