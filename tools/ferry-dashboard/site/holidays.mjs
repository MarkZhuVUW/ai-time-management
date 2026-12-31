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

// Auckland Transport's published 2026–27 holiday service announcement.
// Use explicit dates, never infer next year's closures from a holiday name.
// https://at.govt.nz/bus-train-ferry/service-announcements/holiday-timetables-2026
// Operator timetable and dates rechecked 2026-12-31: https://www.belaire.co.nz/west-harbour-ferry/
export function westHarbourReduced(date){
 return (date>='2026-12-29'&&date<='2026-12-31')||(date>='2027-01-05'&&date<='2027-01-08');
}
export function atHolidayClosure(route,date){
 if(date==='2026-12-25'&&(route==='WSTH'||route==='HOBS'))return 'Christmas Day';
 if(route==='WSTH'&&((date>='2026-12-26'&&date<='2026-12-28')||
                     (date>='2027-01-01'&&date<='2027-01-04')||(date>='2027-01-09'&&date<='2027-01-10')))return 'holiday timetable';
 return null;
}

export function emptyFerrySchedule(route,date,official){
 const closure=atHolidayClosure(route,date);
 if(closure)return {showCount:true,message:'No service · '+closure+' (confirmed by AT).'};
 if(official)return {showCount:true,message:'No departures listed in the AT timetable for this date and direction.'};
 return {showCount:false,message:'AT timetable not verified for this date. Check the official timetable.'};
}
