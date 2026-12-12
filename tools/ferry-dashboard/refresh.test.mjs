import test from 'node:test';
import assert from 'node:assert/strict';
import {refresh,MIRROR} from './site/gtfs-worker.mjs';
import {SOURCE} from './site/gtfs.mjs';

const today='2026-12-08', now=()=>Date.parse('2026-12-08T09:00:00Z');
const rows=[{route:'HOBS',direction:'city',departure:'07:00',arrival:'07:35'}];
const valid={generated:'2026-12-08T08:00:00Z',source:SOURCE,days:{[today]:rows}};
const parse=async()=>structuredClone(valid);
const zip=()=>new Response(new Uint8Array([1,2,3]),{headers:{etag:'"new"','last-modified':'Tue, 08 Dec 2026 08:00:00 GMT'}});
const fail=()=>{throw new TypeError('Failed to fetch (CORS or network)')};
function run(fetcher,cached=null,force=true,extra={}){
 return refresh({cached,today,force},{fetcher,parse,now,...extra});
}
test('official feed works without touching mirror',async()=>{
 const calls=[];
 const r=await run(async url=>{calls.push(url);return zip()});
 assert.deepEqual(calls,[SOURCE]);assert.equal(r.kind,'fresh');
 assert.equal(r.label,'AT direct');assert.equal(r.schedule.validatorSource,SOURCE);
 assert.equal(r.schedule.checkedAt,new Date(now()).toISOString());
});
test('regression: direct CORS failure falls through to official AT mirror',async()=>{
 const calls=[];
 const r=await run(async url=>{calls.push(url);if(url===SOURCE)fail();return zip()});
 assert.deepEqual(calls,[SOURCE,MIRROR]);assert.equal(r.kind,'fresh');
 assert.equal(r.schedule.transportSource,'AT mirror');assert.equal(r.schedule.validatorSource,MIRROR);
 assert.deepEqual(r.schedule.days,valid.days);
});
test('official HTTP failure and invalid ZIP also use mirror',async()=>{
 const a=await run(async url=>url===SOURCE?new Response('',{status:503}):zip());
 assert.equal(a.label,'AT mirror');
 let n=0;
 const b=await run(async()=>zip(),null,true,{parse:async()=>{if(++n===1)throw Error('Invalid ZIP');return valid}});
 assert.equal(b.label,'AT mirror');assert.equal(n,2);
});
test('both fail: no success, no fabricated freshness or schedule replacement',async()=>{
 const cached=structuredClone(valid),before=structuredClone(cached);
 const r=await run(async()=>fail(),cached);
 assert.equal(r.kind,'failed');assert.match(r.message,/AT direct:/);assert.match(r.message,/AT mirror:/);
 assert.equal(r.schedule,undefined);assert.deepEqual(cached,before);
});
test('automatic foreground refresh throttled but manual refresh bypasses',async()=>{
 const cached={...valid,checkedAt:new Date(now()-1000).toISOString()};
 assert.equal((await run(async()=>assert.fail('Unexpected request'),cached,false)).kind,'throttled');
 assert.equal((await run(async()=>zip(),cached,true)).kind,'fresh');
});
test('expired cached dates bypass automatic throttle',async()=>{
 const cached={...valid,days:{'2026-12-07':rows},checkedAt:new Date(now()-1000).toISOString()};
 assert.equal((await run(async()=>zip(),cached,false)).kind,'fresh');
});
test('matching validator skips full download only for its own source',async()=>{
 const cached={...valid,validator:'"new"',validatorSource:MIRROR};
 const calls=[];
 const r=await run(async(url,opts)=>{calls.push([url,opts.method||'GET']);if(url===SOURCE)fail();return zip()},cached);
 assert.deepEqual(calls,[[SOURCE,'GET'],[MIRROR,'HEAD']]);
 assert.equal(r.kind,'unchanged');assert.equal(r.label,'AT mirror');
});
test('HEAD failure cannot be misreported as unchanged',async()=>{
 const cached={...valid,validator:'"new"',validatorSource:SOURCE};
 const calls=[];
 const r=await run(async(url,opts)=>{calls.push(opts.method||'GET');if(opts.method==='HEAD')fail();return zip()},cached);
 assert.deepEqual(calls,['HEAD','GET']);assert.equal(r.kind,'fresh');
});
test('missing coverage or empty schedules rejected on both paths',async()=>{
 for(const days of [{},{[today]:[]}]){
  const r=await run(async()=>zip(),null,true,{parse:async()=>({...valid,days})});
  assert.equal(r.kind,'failed');assert.match(r.message,/does not cover today/);
 }
});
test('known older mirror must not replace newer cached schedule',async()=>{
 const cached={...valid,sourceModifiedAt:'2026-12-09T00:00:00Z'};
 const r=await run(async url=>{if(url===SOURCE)fail();return zip()},cached);
 assert.equal(r.kind,'failed');assert.match(r.message,/Mirror older/);
});
test('oversized download falls back without reading its body',async()=>{
 const r=await run(async url=>url===SOURCE?{ok:true,headers:new Headers({'content-length':'150000001'}),arrayBuffer:()=>assert.fail('Oversized body read')}:zip());
 assert.equal(r.label,'AT mirror');
});
test('request timeout aborts direct path and falls through to mirror',async()=>{
 const r=await run(async(url,{signal})=>{
  if(url===MIRROR)return zip();
  return new Promise((resolve,reject)=>signal.addEventListener('abort',()=>reject(Error('timeout')),{once:true}));
 },null,true,{downloadTimeout:5});
 assert.equal(r.label,'AT mirror');
});
