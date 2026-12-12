// Source: Employment NZ public holidays and anniversary dates, checked 2026-12-08.
// Actual + observed dates are shown for transport planning; not an employment entitlement calculation.
const years={
 2026:{'01-01':"New Year's Day",'01-02':"Day after New Year's Day",'01-26':'Auckland Anniversary Day','02-06':'Waitangi Day','04-03':'Good Friday','04-06':'Easter Monday','04-25':'ANZAC Day','04-27':'ANZAC Day (observed)','06-01':"King's Birthday",'07-10':'Matariki','10-26':'Labour Day','12-25':'Christmas Day','12-26':'Boxing Day','12-28':'Boxing Day (observed)'},
 2027:{'01-01':"New Year's Day",'01-02':"Day after New Year's Day",'01-04':"Day after New Year's Day (observed)",'02-01':'Auckland Anniversary Day','02-06':'Waitangi Day','02-08':'Waitangi Day (observed)','03-26':'Good Friday','03-29':'Easter Monday','04-25':'ANZAC Day','04-26':'ANZAC Day (observed)','06-07':"King's Birthday",'06-25':'Matariki','10-25':'Labour Day','12-25':'Christmas Day','12-26':'Boxing Day','12-27':'Christmas Day (observed)','12-28':'Boxing Day (observed)'}
};
export function holiday(date){return years[date.slice(0,4)]?.[date.slice(5)]??null}
export function holidayCoverage(date){return Object.hasOwn(years,date.slice(0,4))}
export function monthCells(month){
 const first=new Date(month+'-01T12:00:00Z'),offset=(first.getUTCDay()+6)%7,year=first.getUTCFullYear(),m=first.getUTCMonth();
 return Array.from({length:Math.ceil((offset+new Date(Date.UTC(year,m+1,0)).getUTCDate())/7)*7},(_,i)=>{
  const d=new Date(Date.UTC(year,m,1+i-offset,12)),date=d.toISOString().slice(0,10);
  return {date,day:d.getUTCDate(),inMonth:date.startsWith(month+'-'),holiday:holiday(date)};
 });
}
export function shiftMonth(month,delta){const d=new Date(month+'-01T12:00:00Z');d.setUTCMonth(d.getUTCMonth()+delta);return d.toISOString().slice(0,7)}
