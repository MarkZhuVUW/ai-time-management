// Deterministic, pooled-cost-basis planning approximation, not a tax-lot return.
// Dividend yield is included in the total return. Turnover is the share of embedded gains
// realized per year, not an extra return; unrealized gains are not taxed until disposal.
// Australia uses a monthly 1/96 rotation (eight-year mean holding), not individual tax lots.
// Pre-reform gain is retained separately. CPI indexation is an approximation for eligible holdings.
export function investmentStep({balance,basis,oldGain,rate,dividend,turnover,inflation,reform,previousReform}) {
  if(balance<=0) return {balance:0,basis:0,oldGain:0,dividends:0,realized:0,realizedOld:0};
  if(reform&&!previousReform){oldGain=balance-basis;basis=balance;}
  if(reform) basis *= (1+Math.max(0,inflation)/100)**(1/12);
  const dividends=balance*dividend/100/12;
  const next=balance*(1+rate/100)**(1/12);
  basis+=dividends;
  const fraction=1-(1-turnover/100)**(1/12);
  const realizedOld=oldGain*fraction;
  const realized=(next-basis)*fraction+realizedOld;
  basis+=(next-basis)*fraction;
  return {balance:next,basis,oldGain:oldGain-realizedOld,dividends,realized,realizedOld};
}
export function division296(earnings,balance,fx) {
  if(balance<=0)return 0;
  return Math.max(0,earnings)*(0.15*Math.max(0,balance-3000000*fx)/balance+0.10*Math.max(0,balance-10000000*fx)/balance);
}
