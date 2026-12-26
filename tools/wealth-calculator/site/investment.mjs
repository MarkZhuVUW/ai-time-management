// Deterministic, pooled-cost-basis planning approximation, not a tax-lot return.
// Dividend yield is included in the total return. Turnover is the share of embedded gains
// realized per year, not an extra return; unrealized gains are not taxed until disposal.
// The Australian buy-and-hold scenario sets scheduled turnover to zero.
// Pre-reform gain is retained separately. CPI indexation is an approximation for eligible holdings.
export function investmentStep({balance,basis,oldGain,rate,dividend,turnover,inflation,reform,previousReform,reinvestDividends=true}) {
  if(balance<=0) return {balance:0,basis:0,oldGain:0,dividends:0,realized:0,realizedOld:0};
  if(reform&&!previousReform){oldGain=balance-basis;basis=balance;}
  if(reform) basis *= (1+Math.max(0,inflation)/100)**(1/12);
  const dividends=balance*dividend/100/12;
  const next=balance*(1+rate/100)**(1/12)-(reinvestDividends?0:dividends);
  if(reinvestDividends)basis+=dividends;
  const fraction=1-(1-turnover/100)**(1/12);
  const realizedOld=oldGain*fraction;
  const realized=(next-basis)*fraction+realizedOld;
  basis+=(next-basis)*fraction;
  return {balance:next,basis,oldGain:oldGain-realizedOld,dividends,realized,realizedOld};
}
// ITAA 1997 s296-30 to 296-45: relevant earnings above the indexed thresholds.
// The 2026/27 transition uses closing TSB only; later years use the higher
// opening/closing TSB. Forecast threshold indexation uses the selected CPI.
export function division296(earnings,opening,closing,fx,fiscalYear,inflation=2) {
  if(fiscalYear<2026||earnings<=0)return 0;
  const balance=fiscalYear===2026?closing:Math.max(opening,closing);
  if(balance<=0)return 0;
  const steps=Math.floor(20*(1+Math.max(0,inflation)/100)**(fiscalYear-2026)+1e-10);
  const portion=threshold=>Math.round(Math.max(0,balance-threshold*fx)/balance*10000+1e-10)/10000;
  return earnings*(.15*portion(steps*150000)+.10*portion(steps*500000));
}

// General transfer balance cap for a first retirement-phase pension.
// ATO: the cap was introduced July 2017; published caps are fiscal-year
// amounts. From 2026/27, project in $100k CPI steps, anchored to that year.
export function pensionTransferCap(fiscalYear,fx,inflation=2){
  if(fiscalYear<2017)return Infinity;
  const cap=fiscalYear<2021?1600000:fiscalYear<2023?1700000:
    fiscalYear<2025?1900000:fiscalYear===2025?2000000:
    Math.floor(21*(1+Math.max(0,inflation)/100)**(fiscalYear-2026)+1e-10)*100000;
  return cap*fx;
}
export function pensionDrawRate(age){
  return age<65 ? .04 : age<75 ? .05 : age<80 ? .06 : age<85 ? .07 : age<90 ? .09 : age<95 ? .11 : .14;
}
