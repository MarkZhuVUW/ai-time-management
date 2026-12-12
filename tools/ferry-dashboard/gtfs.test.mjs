import test from 'node:test';
import assert from 'node:assert/strict';
import {zipEntries,csvLine,stopKind,extract,covers,versionOf} from './site/gtfs.mjs';
function archive(files){
 const local=[],central=[];let offset=0,cs=0;
 for(const [name,value] of Object.entries(files)){
  const n=Buffer.from(name),data=Buffer.from(value),l=Buffer.alloc(30),c=Buffer.alloc(46);
  l.writeUInt32LE(0x04034b50);l.writeUInt32LE(data.length,18);l.writeUInt32LE(data.length,22);l.writeUInt16LE(n.length,26);
  c.writeUInt32LE(0x02014b50);c.writeUInt32LE(data.length,20);c.writeUInt32LE(data.length,24);c.writeUInt16LE(n.length,28);c.writeUInt32LE(offset,42);
  local.push(l,n,data);central.push(c,n);offset+=l.length+n.length+data.length;cs+=c.length+n.length;
 }
 const e=Buffer.alloc(22);e.writeUInt32LE(0x06054b50);e.writeUInt16LE(Object.keys(files).length,8);e.writeUInt16LE(Object.keys(files).length,10);e.writeUInt32LE(cs,12);e.writeUInt32LE(offset,16);
 const b=Buffer.concat([...local,...central,e]);return b.buffer.slice(b.byteOffset,b.byteOffset+b.byteLength)
}
const feed={
 'routes.txt':'route_id,route_short_name,route_type\nw,WSTH,4\nh,HOBS,4\n',
 'trips.txt':'route_id,service_id,trip_id\nw,s,w1\nw,s,w2\nh,s,h1\nh,s,h2\n',
 'stops.txt':'stop_id,stop_name\nw,West Harbour Ferry Terminal\nh,Hobsonville Point Ferry Terminal\nc,Downtown Ferry Pier\n',
 'stop_times.txt':'trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,drop_off_type\n'+[['w1','w','c'],['w2','c','w'],['h1','h','c'],['h2','c','h']].map(([t,a,b])=>t+',06:00:00,06:00:00,'+a+',1,0,0\n'+t+',06:35:00,06:35:00,'+b+',2,0,0').join('\n')+'\n',
 'calendar.txt':'service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\ns,1,1,1,1,1,0,0,20261201,20261231\n',
 'calendar_dates.txt':'service_id,date,exception_type\ns,20261208,2\ns,20261212,1\n',
 'feed_info.txt':'feed_version\nversion1\n'
};
test('CSV escapes and terminal detection',()=>{assert.deepEqual(csvLine('a,"b,c","x""y"'),['a','b,c','x"y']);assert.equal(stopKind('Downtown Ferry Pier 7'),'CBD')});
test('ZIP and dated GTFS, service removal and addition',async()=>{const b=archive(feed);assert.equal(zipEntries(b).size,7);const s=await extract(b,'2026-12-07',7);assert.equal(s.days['2026-12-07'].length,4);assert.equal(s.days['2026-12-08'].length,0);assert.equal(s.days['2026-12-12'].length,4);assert.equal(s.days['2026-12-13'].length,0);assert.equal(s.feedVersion,'version1');assert.equal(covers(s,'2026-12-07'),true);assert.equal(covers(s,'2026-12-14'),false)});
test('bad zip and expired feed rejected',async()=>{assert.throws(()=>zipEntries(new ArrayBuffer(30)));await assert.rejects(extract(archive(feed),'2027-01-01'))});
test('validator only if readable',()=>{assert.equal(versionOf(new Headers({'etag':'abc'})),'abc');assert.equal(versionOf(new Headers()),null)});
