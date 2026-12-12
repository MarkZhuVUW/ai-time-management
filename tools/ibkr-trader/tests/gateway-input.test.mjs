import test from 'node:test';
import assert from 'node:assert/strict';
import {sendText, sendAction, keys} from '../site/gateway-input.js';

const recorder = () => { const events=[]; return {events, sendKey:(...args)=>events.push(args)}; };
test('complete text preserves repeated letters, punctuation, spaces and Unicode without a held key', () => {
  const rfb=recorder(), text='  Bookkeeper1122!$\\"汉😀 ';
  assert.equal(sendText(rfb,text),Array.from(text).length);
  const pressed=rfb.events.filter((_,i)=>i%2===0).map(e=>e[0]);
  assert.equal(pressed.map(k=>String.fromCodePoint(k>=0x01000000?k-0x01000000:k)).join(''),text);
  for(let i=0;i<rfb.events.length;i+=2){
    assert.deepEqual(rfb.events[i],[pressed[i/2],undefined,true]);
    assert.deepEqual(rfb.events[i+1],[pressed[i/2],undefined,false]);
  }
  assert.equal(sendText(recorder(),'a'.repeat(256)),256);
});
test('invalid text cannot partially type or inject Enter, Tab or control characters', () => {
  for(const text of ['',null,123,'a'.repeat(257),'valid\nlogin','ok\r','ok\t','ok\x00','ok\x7f','ok\x85','ok\ud800']){
    const rfb=recorder();assert.throws(()=>sendText(rfb,text));assert.deepEqual(rfb.events,[]);
  }
});
test('explicit actions release each key and Control before destructive editing ends', () => {
  for(const action of Object.keys(keys)){
    const rfb=recorder();sendAction(rfb,action);
    assert.deepEqual(rfb.events,[[keys[action],undefined,true],[keys[action],undefined,false]]);
  }
  const rfb=recorder();sendAction(rfb,'clear');
  assert.deepEqual(rfb.events,[[0xffe3,undefined,true],[0x61,undefined,true],[0x61,undefined,false],
    [0xffe3,undefined,false],[keys.backspace,undefined,true],[keys.backspace,undefined,false]]);
  assert.throws(()=>sendAction(rfb,'submit-order'));
});
test('a failed send still attempts to release the key and any Control modifier', () => {
  const events=[], rfb={sendKey:(key,code,down)=>{events.push([key,down]);if(key===0x61&&down)throw Error('disconnected');}};
  assert.throws(()=>sendText(rfb,'ab'));
  assert.deepEqual(events,[[0x61,true],[0x61,false]]);
  events.length=0;assert.throws(()=>sendAction(rfb,'clear'));
  assert.deepEqual(events,[[0xffe3,true],[0x61,true],[0x61,false],[0xffe3,false]]);
});
