import test from 'node:test';import assert from 'node:assert/strict';
import {tripStatus,liveUpcoming,alertsFor,fresh} from './site/realtime.mjs';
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
