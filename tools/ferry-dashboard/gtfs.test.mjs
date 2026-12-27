import test from 'node:test';
import assert from 'node:assert/strict';
import {deflateRawSync} from 'node:zlib';
import {zipEntries,csvLine,stopKind,extract,covers,versionOf} from './site/gtfs.mjs';
function archive(files,compressed=false){
 const local=[],central=[];let offset=0,cs=0;
 for(const [name,value] of Object.entries(files)){
  const n=Buffer.from(name),raw=Buffer.from(value),data=compressed?deflateRawSync(raw):raw,l=Buffer.alloc(30),c=Buffer.alloc(46);
  l.writeUInt32LE(0x04034b50);l.writeUInt32LE(data.length,18);l.writeUInt32LE(raw.length,22);l.writeUInt16LE(compressed?8:0,8);l.writeUInt16LE(n.length,26);
  c.writeUInt32LE(0x02014b50);c.writeUInt32LE(data.length,20);c.writeUInt32LE(raw.length,24);c.writeUInt16LE(compressed?8:0,10);c.writeUInt16LE(n.length,28);c.writeUInt32LE(offset,42);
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

test('deflated AT-style feed accepts BOM, CRLF, missing final newline, and ignores non-ferry trips',async()=>{
 const formatted={...feed,
  'routes.txt':'\uFEFF'+feed['routes.txt']+'x,WSTH,3\n',
  'trips.txt':feed['trips.txt']+'x,s,bus\n',
  'stops.txt':feed['stops.txt']+'x,Ordinary street stop\n',
  'stop_times.txt':feed['stop_times.txt']+'bus,09:00:00,09:00:00,w,1,0,0\nbus,09:10:00,09:10:00,c,2,0,0\n',
 };
 for(const name of Object.keys(formatted))formatted[name]=formatted[name].trimEnd().replaceAll('\n','\r\n');
 const result=await extract(archive(formatted,true),'2026-12-07',1);
 assert.deepEqual(result.days['2026-12-07'].map(row=>row.tripId).sort(),['h1','h2','w1','w2']);
 assert.equal(result.feedVersion,'version1');
});

test('calendar exceptions alone define coverage and missing feed metadata is not fabricated',async()=>{
 const onlyDates={...feed,'calendar_dates.txt':'service_id,date,exception_type\ns,20261207,1\ns,20261209,2\n'};
 delete onlyDates['calendar.txt'];delete onlyDates['feed_info.txt'];
 const s=await extract(archive(onlyDates),'2026-12-07',3);
 assert.equal(s.feedVersion,null);assert.equal(s.days['2026-12-07'].length,4);
 assert.equal(covers(s,'2026-12-08'),false);assert.deepEqual(s.days['2026-12-09'],[]);
 assert.equal(covers(null,'2026-12-07'),false);assert.equal(covers({},'2026-12-07'),false);
 assert.equal(versionOf(new Headers({'last-modified':'Mon, 07 Dec 2026 00:00:00 GMT'})),'Mon, 07 Dec 2026 00:00:00 GMT');
});

test('ZIP format violations and unsupported compression are rejected before interpreting a feed',()=>{
 const corrupt=(change)=>{const b=archive(feed),v=new DataView(b);const central=v.getUint32(b.byteLength-6,true);change(v,central);return b};
 for(const [label,change,expected] of [
  ['central signature',(v,c)=>v.setUint32(c,0,true),/Invalid central directory/],
  ['local signature',v=>v.setUint32(0,0,true),/Invalid local header/],
  ['unsupported compression',(v,c)=>v.setUint16(c+10,99,true),/Unsupported ZIP entry/],
  ['oversized inflated data',(v,c)=>v.setUint32(c+24,350000001,true),/Unsupported ZIP entry/],
  ['truncated payload',(v,c)=>v.setUint32(c+20,400000000,true),/Unsupported ZIP entry/],
 ])assert.throws(()=>zipEntries(corrupt(change)),expected,label);
});

test('incomplete or invalid timetable cannot be presented as a valid route update',async()=>{
 await assert.rejects(extract(archive({...feed,'routes.txt':'route_id,route_short_name,route_type\nw,WSTH,4\n'}),'2026-12-07',1),/Missing ferry routes/);
 // Restriction on a terminal pickup removes one direction, not only the departure time.
 const restricted=feed['stop_times.txt'].replace('w1,06:00:00,06:00:00,w,1,0,0','w1,06:00:00,06:00:00,w,1,1,0');
 await assert.rejects(extract(archive({...feed,'stop_times.txt':restricted}),'2026-12-07',1),/Missing directions/);
 const invalid=feed['stop_times.txt'].replace('w1,06:00:00,06:00:00,w','w1,06:00:00,48:00:00,w');
 await assert.rejects(extract(archive({...feed,'stop_times.txt':invalid}),'2026-12-07',1),/Invalid GTFS time/);
});
