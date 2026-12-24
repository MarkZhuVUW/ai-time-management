import test from 'node:test';import assert from 'node:assert/strict';
import {tripStatus,liveUpcoming,alertsFor,fresh,displayTime} from './site/realtime.mjs';
const now=new Date('2026-12-08T00:00:00Z'),date='2026-12-08',ts=now.getTime()/1000;
const row={route:'WSTH',routeId:'w',tripId:'t',originStop:'a',destStop:'b',originSequence:1,destSequence:2,direction:'city',departure:'13:05',arrival:'13:40'};
const data={days:{[date]:[row,{...row,tripId:'next',departure:'13:30'}]}};
const feed=(trip={},stop_time_update=[],header=ts)=>({header:{timestamp:header},entity:[{trip_update:{trip:{trip_id:'t',route_id:'w',start_date:'20261208',...trip},stop_time_update}}]});
test('numeric and string cancellation, excluded from next departures',()=>{for(const schedule_relationship of [3,'CANCELED','CANCELLED']){const rt=feed({schedule_relationship});assert.equal(tripStatus(row,date,rt,now).status,'cancelled');assert.ok(!liveUpcoming(data,now,'city',rt).some(r=>r.tripId==='t'))}});
test('wrong service date, stale feed, no match, old snapshot all unknown',()=>{assert.equal(tripStatus(row,date,feed({start_date:'20261209'}),now).status,'unknown');assert.equal(tripStatus(row,date,feed({},[],ts-121),now).status,'unknown');assert.equal(tripStatus({...row,tripId:'other'},date,feed(),now).status,'unknown');assert.equal(tripStatus({...row,tripId:undefined},date,feed(),now).status,'unknown');assert.equal(tripStatus(row,date,feed(),now).status,'unknown')});
test('station-specific delay and updated countdown',()=>{const rt=feed({},[{stop_sequence:1,departure:{delay:600}},{stop_sequence:2,arrival:{delay:720}}]);assert.deepEqual(tripStatus(row,date,rt,now),{status:'live',depMinute:795,arrMinute:832,delay:10});assert.equal(liveUpcoming(data,now,'city',rt)[0].delta,15)});
test('skipped origin and destination; unrelated stop does not cancel',()=>{assert.equal(tripStatus(row,date,feed({},[{stop_sequence:1,schedule_relationship:1}]),now).status,'cancelled');assert.equal(tripStatus(row,date,feed({},[{stop_sequence:2,schedule_relationship:3}]),now).status,'cancelled');assert.equal(tripStatus(row,date,feed({},[{stop_sequence:7,schedule_relationship:1}]),now).status,'unknown')});
test('only active matching route alerts',()=>{const alert=(route,end)=>({alert:{informed_entity:[{route_id:route}],active_period:[{end}],header_text:{translation:[{text:'Disruption'}]}}});assert.equal(alertsFor(data,{header:{timestamp:ts},entity:[alert('w',ts+60),alert('other',ts+60),alert('w',ts-1)]},now).length,1);assert.equal(fresh({header:{timestamp:ts-1000},entity:[]},now),false)});

test('explicit cancellation persists when recorded earlier in a fresh full feed',()=>{const rt=feed({schedule_relationship:3});rt.entity[0].trip_update.timestamp=ts-3600;assert.equal(tripStatus(row,date,rt,now).status,'cancelled')});

test('next six are ordered by predicted departure across both routes',()=>{
 const rows=['13:50','13:25','13:40','13:10','13:45','13:20','13:15','13:05'].map((departure,i)=>({
  ...row,departure,tripId:i===7?'t':String(i),route:i%2?'WSTH':'HOBS'
 }));
 const delayed=feed({},[{stop_sequence:1,departure:{delay:2100}}]);
 const actual=liveUpcoming({days:{[date]:rows}},now,'city',delayed);
 assert.deepEqual(actual.map(r=>r.delta),[10,15,20,25,40,40]);
 assert.equal(actual.find(r=>r.tripId==='t').rt.depMinute,820);
});

test('epoch predictions win over delay and cross midnight into the next service day',()=>{
 const late={...row,departure:'23:55',arrival:'23:59'};
 // 2026-12-08T11:10Z is 2026-12-09 00:10 in Auckland (NZDT, UTC+13).
 const depEpoch=Date.parse('2026-12-08T11:10:00Z')/1000;
 const arrEpoch=Date.parse('2026-12-08T11:44:00Z')/1000;
 const rt=feed({},[
  {stop_sequence:1,departure:{time:depEpoch,delay:9999}},
  {stop_sequence:2,arrival:{time:String(arrEpoch),delay:9999}},
 ]);
 assert.deepEqual(tripStatus(late,date,rt,now),{status:'live',depMinute:1450,arrMinute:1484,delay:15});
});

test('non-positive or invalid epoch falls back to delay; negative delay means early',()=>{
 const rt=feed({},[
  {stop_sequence:1,departure:{time:0,delay:-300}},
  {stop_sequence:2,arrival:{time:'not-a-time',delay:-180}},
 ]);
 assert.deepEqual(tripStatus(row,date,rt,now),{status:'live',depMinute:780,arrMinute:817,delay:-5});
 const noPrediction=feed({},[{stop_sequence:1,departure:{time:-5}}]);
 assert.equal(tripStatus(row,date,noPrediction,now).status,'unknown');
});

test('malformed realtime values cannot hide the scheduled departure list',()=>{
 for(const stops of [
  [{stop_sequence:1,departure:{time:'99999999999999'}}],
  [null],{},[{stop_sequence:1,departure:{delay:false}}],
  [{stop_sequence:1,departure:{delay:'  '}}]
 ]){
  const rt=feed({},stops);rt.entity.unshift(null);
  assert.deepEqual(tripStatus(row,date,rt,now),{status:'unknown'});
  const departures=liveUpcoming(data,now,'city',rt);
  assert.equal(departures[0].tripId,'t');
  assert.equal(departures[0].delta,5);
  assert.equal(departures[0].rt.status,'unknown');
 }
 // A broken epoch does not override a valid delay on the same event.
 const rt=feed({},[null,{stop_sequence:1,departure:{time:'99999999999999',delay:120}}]);
 assert.deepEqual(tripStatus(row,date,rt,now),{status:'live',depMinute:787,arrMinute:null,delay:2});
});

test('fresh timestamp boundaries, ambiguity and date-less service matching',()=>{
 for(const stamp of [ts-120,ts+30,String(ts)])assert.equal(fresh({header:{timestamp:stamp},entity:[]},now),true);
 for(const stamp of [ts-121,ts+31,null,' ',false,'invalid'])assert.equal(fresh({header:{timestamp:stamp},entity:[]},now),false);
 assert.equal(fresh(null,now),false);
 assert.equal(fresh({header:{timestamp:ts},entity:{}},now),false);
 const prediction=[{stop_id:'a',departure:{delay:60}}];
 assert.equal(tripStatus(row,date,feed({route_id:'other'},prediction),now).status,'unknown');
 const duplicate=feed({},prediction);duplicate.entity.push(duplicate.entity[0]);
 assert.equal(tripStatus(row,date,duplicate,now).status,'unknown');
 const stale=feed({},prediction);stale.entity[0].trip_update.timestamp=ts-121;
 assert.equal(tripStatus(row,date,stale,now).status,'unknown');
 const withoutDate=feed({start_date:undefined},prediction);
 assert.equal(tripStatus(row,date,withoutDate,now).delay,1);
 assert.equal(tripStatus(row,'2026-12-09',withoutDate,now).status,'unknown');
 assert.equal(tripStatus({...row,departure:'25:05'},date,withoutDate,now).status,'unknown');
 const arriving=feed({},[{stop_id:'b',arrival:{delay:180}}]);
 assert.deepEqual(tripStatus(row,date,arriving,now),{status:'live',depMinute:null,arrMinute:823,delay:null});
});

test('bad alert entries fail closed without suppressing other applicable alerts',()=>{
 const valid={alert:{informed_entity:[{trip:{trip_id:'t'}}],header_text:{translation:[null,{language:'mi',text:'Pānui'},{language:'en',text:'Service change'}]},description_text:{translation:[{text:'Check terminal'}]}}};
 const ferry={alert:{informed_entity:[null,{route_type:'4'}],active_period:[{start:ts-1,end:ts+1}],header_text:{translation:[{text:'Ferry alert'}]}}};
 const bad=[
  null,{alert:{informed_entity:{} }},{alert:{informed_entity:[{route_id:'w'}],active_period:{},header_text:{translation:[{text:'Unverified'}]}}},
  {alert:{informed_entity:[{route_id:'w'}],active_period:[null,{start:'invalid'}],header_text:{translation:[{text:'Unverified'}]}}},
  {alert:{informed_entity:[{route_id:'w'}],header_text:{translation:{}}}},
  {alert:{informed_entity:[{route_id:'w'}],active_period:[{start:ts+1}],header_text:{translation:[{text:'Future'}]}}}
 ];
 const alerts={header:{timestamp:ts},entity:[...bad,valid,ferry]};
 assert.deepEqual(alertsFor(data,alerts,now),[{title:'Service change',description:'Check terminal'},{title:'Ferry alert',description:''}]);
 assert.deepEqual(alertsFor(data,{...alerts,header:{timestamp:ts-301}},now),[]);
});

test('display uses scheduled fallback and normalizes service-day minutes',()=>{
 assert.equal(displayTime(null,'13:05'),'13:05');
 assert.equal(displayTime(1450,'23:55'),'00:10');
 assert.equal(displayTime(-5,'00:05'),'23:55');
});
