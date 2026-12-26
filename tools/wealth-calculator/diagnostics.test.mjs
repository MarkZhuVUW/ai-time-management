import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createDiagnostics,startDiagnostics,diagnosticStorageName} from './site/diagnostics.mjs';
const ts=Date.parse('2026-12-26T12:00:00Z'), day=86400000;
function memory(){let raw=null;return {getItem:k=>{assert.equal(k,diagnosticStorageName);return raw},setItem:(k,x)=>{assert.equal(k,diagnosticStorageName);raw=x},get raw(){return raw;}};}
test('privacy allowlist, 15 UTC dates, bounded counters and invalid stored rows',()=>{
 const store=memory(),clock=()=>ts;
 store.setItem(diagnosticStorageName,JSON.stringify({'2026-12-11':{error:{count:1,last:ts-15*day}},'2026-12-12':{error:{count:1,last:ts-14*day}},'2026-12-26':{error:{count:12000,last:ts-100,raw:'SYNTHETIC_PRIVATE'},'SYNTHETIC_PRIVATE':{count:1,last:ts},rejection:{count:1,last:ts+1},resource:{count:-3,last:ts},startup:{count:1,last:ts-3*day}},'2026-12-27':{error:{count:1,last:ts+day}}}));
 const log=createDiagnostics({storage:()=>store,clock});assert.equal(log.record('SYNTHETIC_PRIVATE'),false);assert.equal(log.record('error'),true);
 assert.deepEqual(log.read(),{'2026-12-12':{error:{count:1,last:ts-14*day}},'2026-12-26':{error:{count:9999,last:ts}}});assert.equal(store.raw.includes('SYNTHETIC_PRIVATE'),false);
});
test('unavailable storage falls back to bounded private memory and warns once',()=>{
 let time=ts,warns=0;const log=createDiagnostics({storage:()=>{throw Error('private error')},clock:()=>time,warn:()=>warns++});
 assert.equal(log.record('plan-network'),false);assert.equal(log.record('plan-network'),false);assert.equal(warns,1);
 assert.equal(log.read()['2026-12-26']['plan-network'].count,2);time+=15*day;assert.deepEqual(log.read(),{});assert.equal(warns,1);
});
test('global error, rejection, resource and foreground handling retain no original detail',()=>{
 const store=memory(),log=createDiagnostics({storage:()=>store,clock:()=>ts}),events={},document={hidden:false,addEventListener:(name,cb)=>events[name]=cb},target={addEventListener:(name,cb)=>events[name]=cb};
 startDiagnostics(target,document,log);events.error({target,message:'SYNTHETIC_PRIVATE'});events.error({target:{src:'SYNTHETIC_PRIVATE'}});events.unhandledrejection({reason:'SYNTHETIC_PRIVATE'});events.pageshow();events.visibilitychange();
 assert.deepEqual(Object.keys(log.read()['2026-12-26']).sort(),['error','rejection','resource']);assert.equal(store.raw.includes('SYNTHETIC_PRIVATE'),false);
});
