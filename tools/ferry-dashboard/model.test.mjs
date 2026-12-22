import test from 'node:test';import assert from 'node:assert/strict';import {localParts,addDate,fallback,upcoming,byDay,scheduleFor} from './site/model.mjs';
test('Auckland summer and winter DST',()=>{assert.equal(localParts(new Date('2026-12-07T01:42:00Z')).time,'14:42');assert.equal(localParts(new Date('2026-06-01T01:42:00Z')).time,'13:42')});
test('weekday counts match published PDF',()=>{assert.equal(fallback('2026-12-07').length,65);assert.equal(fallback('2026-12-11').length,66)});
test('weekend and Friday-only sailings',()=>{assert.equal(fallback('2026-12-12').length,16);assert.equal(fallback('2026-12-13').length,14);assert.ok(fallback('2026-12-11').some(r=>r.route==='WSTH'&&r.departure==='21:00'));assert.ok(!fallback('2026-12-07').some(r=>r.route==='WSTH'&&r.departure==='21:00'))});
test('next departures sorted across routes',()=>{const a=upcoming(null,new Date('2026-12-07T01:42:00Z'),'city');assert.deepEqual(a.map(r=>r.departure),['15:05','15:05','15:30','15:45','15:55','16:20']);assert.equal(a[0].departure,'15:05');assert.equal(a[0].delta,23);assert.equal(a[1].departure,'15:05')});
test('roll over after last sailing',()=>{const a=upcoming(null,new Date('2026-12-07T10:06:00Z'),'city');assert.equal(a[0].date,'2026-12-08');assert.equal(a[0].departure,'06:25')});
test('date override including no service',()=>{const data={days:{'2026-12-07':[]}};assert.deepEqual(byDay(data,'2026-12-07','city'),{official:true,rows:[]});assert.equal(scheduleFor(data,'2026-12-08').official,false)});
test('date math and explicit unknown holiday',()=>{assert.equal(addDate('2026-12-31',1),'2027-01-01');assert.equal(fallback('2026-12-25').length,0)});

test('no location permission or GPS control; both manual controls remain',async()=>{const {readFile}=await import('node:fs/promises');const [html,app]=await Promise.all(['index.html','app.mjs'].map(n=>readFile(new URL('./site/'+n,import.meta.url),'utf8')));assert.doesNotMatch(html,/id="locate"|gpsStatus/);assert.doesNotMatch(app,/geolocation|directionFromPosition|gpsStatus/);assert.match(html,/id="city"/);assert.match(html,/id="home"/)});

test('exact departure is included only before its first elapsed second; day view sorts tie by route',()=>{
 const date='2027-02-03';
 const row={direction:'city',departure:'13:00',arrival:'13:30'};
 const data={days:{[date]:[{...row,route:'WSTH'},{...row,route:'HOBS'},{...row,departure:'12:59',route:'WSTH'},{...row,direction:'home',route:'HOBS'}]}};
 const exact=upcoming(data,new Date('2027-02-03T00:00:00Z'),'city');
 assert.deepEqual(exact.slice(0,2).map(r=>r.route),['HOBS','WSTH']);
 assert.equal(exact[0].delta,0);
 const elapsed=upcoming(data,new Date('2027-02-03T00:00:01Z'),'city');
 assert.ok(elapsed.every(r=>r.date!==date||r.departure>'13:00'));
 assert.deepEqual(byDay(data,date,'city').rows.map(r=>r.route),['WSTH','HOBS','WSTH']);
});
