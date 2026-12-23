import test from 'node:test';
import assert from 'node:assert/strict';
import {manualOrderDisplay,visibleManualOrders,manualOrderTimeLabel} from '../site/model.js';

test('order status colors respect IBKR status and session, never stale green',()=>{
  const row={session:'REGULAR',session_eligibility:'open',market_session:'Regular',observed:true,status:'Submitted'};
  assert.deepEqual(manualOrderDisplay(row),{session:'Regular',market:'Session open · Regular',tone:'working',status:'Submitted'});
  for(const [status,tone] of [['Filled','filled'],['Cancelled','cancelled'],['Canceled','cancelled'],['ApiCancelled','cancelled'],['Rejected','cancelled'],['PendingCancel','cancel-pending'],['PendingSubmit','pending'],['ApiPending','pending'],['PreSubmitted','held'],['Inactive','inactive'],['Other','unknown']]){
    assert.equal(manualOrderDisplay({...row,status}).tone,tone);
  }
  assert.equal(manualOrderDisplay({...row,session_eligibility:'closed'}).tone,'inactive');
  assert.equal(manualOrderDisplay({...row,session_eligibility:'unknown'}).tone,'unknown');
  assert.equal(manualOrderDisplay({...row,observed:false}).tone,'unknown');
  assert.equal(manualOrderDisplay({...row,cancel_pending:true}).tone,'cancel-pending');
  assert.equal(manualOrderDisplay({...row,session:'EXTENDED'}).session,'Regular + extended');
  assert.equal(manualOrderDisplay({...row,session:'ALL_DAY'}).session,'24-hour');
  assert.equal(manualOrderDisplay({}).status,'Unverified');
  assert.equal(manualOrderDisplay({...row,session_eligibility:'ended'}).market,'Order closed · Regular');
});

test('hide only cancellations, sort verified original submission times newest first, unknowns stable',()=>{
  const old={symbol:'OLD',status:'Submitted',submitted_at:100,submitted_time_source:'rad_request'};
  const unknownA={symbol:'UNKNOWN1',status:'Submitted',submitted_at:99999};
  const canceled=[{status:'Cancelled'},{status:'Canceled'},{status:'ApiCancelled'},{status:'ApiCanceled'},{status:'api-cancelled'}];
  const pending={symbol:'PENDING',status:'PendingCancel',submitted_at:200,submitted_time_source:'broker'};
  const rejected={symbol:'REJECTED',status:'Rejected',submitted_at:200,submitted_time_source:'broker'};
  const newest={symbol:'NEW',status:'PreSubmitted',submitted_at:300,submitted_time_source:'broker'};
  const unknownB={symbol:'UNKNOWN2',status:'Filled',submitted_at:'invalid',submitted_time_source:'broker'};
  const rows=[unknownA,old,...canceled,pending,rejected,newest,unknownB];
  assert.deepEqual(visibleManualOrders(rows).map(r=>r.symbol),['NEW','PENDING','REJECTED','OLD','UNKNOWN1','UNKNOWN2']);
  assert.equal(rows.length,11);assert.equal(rows[0],unknownA);
  assert.match(manualOrderTimeLabel(old),/^Sent by RadTrader /);
  assert.match(manualOrderTimeLabel(newest),/^Submitted .*NZ time$/);
  assert.equal(manualOrderTimeLabel(unknownA),'Submission time unavailable');
  assert.equal(manualOrderTimeLabel(unknownB),'Submission time unavailable');
});
