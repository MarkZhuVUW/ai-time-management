import test from 'node:test';
import assert from 'node:assert/strict';
import {createDiagnostics,startDiagnostics,diagnosticStorageName} from './site/diagnostics.mjs';
const DAY=86400000;
function storage(){
 const data=new Map();
 return {getItem:k=>data.get(k)??null,setItem:(k,v)=>data.set(k,String(v))};
}
test('retains only last fifteen UTC calendar days with bounded fixed codes, never raw details',()=>{
 const s=storage(),start=Date.UTC(2026,11,1);let now=start;
 const log=createDiagnostics({storage:()=>s,clock:()=>now});
 for(let i=0;i<30;i++){now=start+i*DAY;assert.equal(log.record('error'),true);log.record('rejection');}
 assert.equal(log.record('secret:https://test.invalid/private'),false);
 const data=log.read();assert.equal(Object.keys(data).length,15);
 assert.equal(Object.keys(data).sort()[0],'2026-12-16');
 assert.deepEqual(data['2026-12-30'].error,{count:1,last:now});
 assert.ok(!s.getItem(diagnosticStorageName).includes('secret'));
 for(let i=0;i<10001;i++)log.record('error');
 assert.equal(log.read()['2026-12-30'].error.count,9999);
});
test('does not retain unknown fields, invalid records, future timestamps or raw data in corrupted stored state',()=>{
 const s=storage(),now=Date.UTC(2026,11,26,12);
 s.setItem(diagnosticStorageName,JSON.stringify({'2026-12-26':{error:{count:2,last:now,stack:'private'},resource:{count:1,last:1e100},unknown:{count:1,last:now},rejection:{count:1,last:now+1}}, '2026-11-01':{error:{count:1,last:now}},'2026-12-27':{error:{count:1,last:now+DAY}}}));
 const log=createDiagnostics({storage:()=>s,clock:()=>now});assert.deepEqual(log.read(),{'2026-12-26':{error:{count:2,last:now}}});
 s.setItem(diagnosticStorageName,'not a json document');assert.equal(log.record('error'),true);assert.equal(JSON.parse(s.getItem(diagnosticStorageName))['2026-12-26'].error.count,3);
});
test('storage write or read failure retains session memory, warns once, and never throws',()=>{
 let warns=0;const now=Date.UTC(2026,11,26);const s={getItem:()=>null,setItem:()=>{throw Error('private')}};
 const log=createDiagnostics({storage:()=>s,clock:()=>now,warn:()=>warns++});
 assert.equal(log.record('error'),false);assert.equal(log.record('error'),false);
 assert.equal(log.read()['2026-12-26'].error.count,2);assert.equal(warns,1);
});
test('global error and resource error and unhandled rejection use fixed event names',()=>{
 const events={},docEvents={},records=[];const target={addEventListener:(k,cb)=>events[k]=cb};const document={hidden:false,addEventListener:(k,cb)=>docEvents[k]=cb};
 let reads=0;
 startDiagnostics(target,document,{read:()=>reads++,record:code=>records.push(code)});
 events.error({target,message:'secret'});events.error({target:{src:'private'}});events.unhandledrejection({reason:'secret'});
 events.pageshow();docEvents.visibilitychange();assert.equal(reads,3);
 assert.deepEqual(records,['error','resource','rejection']);
});

test('unreadable persistent store degrades safely into memory without repeated I/O',()=>{
 const now=Date.UTC(2026,11,26,12);let reads=0,writes=0,warnings=0;
 const s={getItem(){reads++;throw Error('private storage');},setItem(){writes++;}};
 const log=createDiagnostics({storage:()=>s,clock:()=>now,warn:()=>warnings++});
 assert.equal(log.record('snapshot-timeout'),false);
 assert.equal(log.record('snapshot-timeout'),false);
 assert.deepEqual(log.read(),{'2026-12-26':{'snapshot-timeout':{count:2,last:now}}});
 assert.equal(reads,1);assert.equal(writes,0);assert.equal(warnings,1);
});

test('hidden visibility changes avoid storage writes; missing document is safe',()=>{
 const events={},docEvents={};let reads=0;
 const target={addEventListener:(k,cb)=>events[k]=cb};
 const doc={hidden:true,addEventListener:(k,cb)=>docEvents[k]=cb};
 const log={read:()=>reads++,record:()=>{throw Error('unexpected event');}};
 startDiagnostics(target,doc,log);
 docEvents.visibilitychange();assert.equal(reads,1);
 doc.hidden=false;docEvents.visibilitychange();assert.equal(reads,2);
 startDiagnostics(target,null,log);events.pageshow();assert.equal(reads,4);
});

test('malformed stored event counters and wrong UTC days are discarded before a valid event is written',()=>{
 const s=storage(),now=Date.UTC(2026,11,26,12);
 const log=createDiagnostics({storage:()=>s,clock:()=>now});
 for(const value of [null,[],17,{'2026-12-26':null},{'2026-12-26':{
  error:null,rejection:{count:0,last:now},resource:{count:1.5,last:now},
  pwa:{count:1,last:now-DAY},'storage-read':{count:2,last:'not-time'}
 }},{'bad-key':{error:{count:3,last:now}}}]){
  s.setItem(diagnosticStorageName,JSON.stringify(value));
  assert.equal(log.record('gtfs-timeout'),true);
  assert.deepEqual(log.read(),{'2026-12-26':{'gtfs-timeout':{count:1,last:now}}});
 }
});
