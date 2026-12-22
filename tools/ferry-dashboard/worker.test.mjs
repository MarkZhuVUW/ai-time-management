import test from 'node:test';
import assert from 'node:assert/strict';

test('GTFS worker message contract returns one response for cached and malformed input',async()=>{
 const responses=[],prior=globalThis.self;
 globalThis.self={postMessage:m=>responses.push(m)};
 try{
  await import('./site/gtfs-worker.mjs');
  assert.equal(typeof self.onmessage,'function');
  await self.onmessage({data:{today:'2027-02-03',cached:{days:{'2027-02-03':[]},checkedAt:new Date().toISOString()}}});
  assert.deepEqual(responses,[{kind:'throttled'}]);
  await self.onmessage({data:null});
  assert.equal(responses.length,2);
  assert.equal(responses[1].kind,'failed');
  assert.ok(responses[1].message);
  assert.equal(responses[1].schedule,undefined);
 }finally{
  if(prior===undefined)delete globalThis.self;else globalThis.self=prior;
 }
});
