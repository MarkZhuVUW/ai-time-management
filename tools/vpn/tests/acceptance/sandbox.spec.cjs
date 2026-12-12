const {test,expect}=require('./fixtures.cjs');
const {createHmac}=require('node:crypto');
test.use({simulatedProvider:true});

test('SANDBOX-02 simulated-provider checkout, signed webhook, replay, reconciliation and refund',async({page,context,vpn})=>{
  const s=await vpn.seed();const before=await vpn.get('/api/state');await vpn.customerLogin(page,s.token);
  await page.locator('#plans button').click();await expect(page.locator('#checkoutLink')).toBeVisible();
  expect(await page.locator('#checkoutLink').getAttribute('href')).toMatch(/^https:\/\/checkout\.stripe\.com\//);
  await expect(page.locator('#sandboxOrders')).toContainText('pending');let order=(await vpn.get('/api/state')).sandbox_orders[0];
  const session={id:order.session_id,livemode:false,mode:'payment',client_reference_id:order.id,amount_total:500,currency:'nzd',payment_status:'paid',payment_intent:'pi_'+order.id};
  const body=JSON.stringify({id:'evt_fixture_browser',type:'checkout.session.completed',livemode:false,data:{object:session}});
  const stamp=Math.floor(Date.now()/1000);const signature='t='+stamp+',v1='+createHmac('sha256',vpn.webhookSecret).update(stamp+'.'+body).digest('hex');
  async function webhook(sig,status){const r=await fetch(vpn.origin+'/api/sandbox/webhook',{method:'POST',headers:{'Content-Type':'application/json','Stripe-Signature':sig},body});expect(r.status).toBe(status);return r.json();}
  await webhook('invalid',400);expect((await webhook(signature,200)).duplicate).toBe(false);expect((await webhook(signature,200)).duplicate).toBe(true);
  await page.locator('#refresh').click();await expect(page.locator('#sandboxOrders')).toContainText('paid');
  await page.locator('#sandboxOrders button').click();await expect(page.locator('#sandboxOrders')).toContainText('paid');
  const admin=await context.newPage();await vpn.adminLogin(admin);await admin.locator('nav [data-tab=receipts]').click();admin.once('dialog',d=>d.accept());
  await admin.locator('#sandboxRows button').click();await expect(admin.locator('#message')).toContainText('\u64cd\u4f5c\u6210\u529f');
  await page.locator('#sandboxOrders button').click();await expect(page.locator('#sandboxOrders')).toContainText('refunded');
  const after=await vpn.get('/api/state');expect(after.receipts).toEqual(before.receipts);expect(after.subscriptions).toEqual(before.subscriptions);expect(after.sandbox_orders[0].refunded).toBe(500);
});
