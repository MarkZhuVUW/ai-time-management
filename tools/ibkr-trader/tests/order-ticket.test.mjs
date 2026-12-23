import test from 'node:test';
import assert from 'node:assert/strict';
import {manualOrderDisplay} from '../site/model.js';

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
