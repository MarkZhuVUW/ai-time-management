const {test,expect,KEY,CLIENT,CLIENT2,NODE}=require('./fixtures.cjs');

test('ADMIN-01 authenticated login, logout and browser-memory credentials',async({page,vpn})=>{
  await vpn.get('/api/state','invalid',401);
  await page.goto(vpn.origin);await page.locator('#token').fill('invalid');await page.locator('#loginForm button').click();
  await expect(page.locator('#message')).toContainText('Authentication required');await expect(page.locator('#workspace')).toBeHidden();
  await vpn.adminLogin(page);await expect(page.locator('#token')).toHaveValue('');
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain(vpn.admin);
  await page.locator('#logout').click();await expect(page.locator('#loginForm')).toBeVisible();
  await expect(page.locator('#workspace')).toBeHidden();
});

test('ADMIN-02 create, disable and re-enable users without reviving revoked tokens',async({page,vpn})=>{
  await vpn.adminLogin(page);const email='lifecycle@fixture.example';
  await page.locator('#users form[data-api] input[name=email]').fill(email);await vpn.submit(page,'#users form[data-api]','/api/users');
  const row=page.locator('#userRows .entry').filter({hasText:email});await expect(row).toBeVisible();
  await row.getByRole('button',{name:'\u7b7e\u53d1\u5ba2\u6237\u4ee4\u724c',exact:true}).click();
  await expect(page.locator('#issuedToken')).toBeVisible();const token=await page.locator('#issuedValue').textContent();
  await vpn.get('/api/customer/state',token);
  await row.getByRole('button',{name:'\u505c\u7528',exact:true}).click();
  await expect.poll(async()=> (await vpn.get('/api/state')).users[0].enabled).toBe(0);
  await vpn.get('/api/customer/state',token,401);
  await row.getByRole('button',{name:'\u542f\u7528',exact:true}).click();
  await expect.poll(async()=> (await vpn.get('/api/state')).users[0].enabled).toBe(1);
  await vpn.get('/api/customer/state',token,401);
  await page.locator('#clearIssued').click();await expect(page.locator('#issuedValue')).toHaveText('');
});

test('PLAN-01 plan input validation and sales availability persist',async({page,vpn})=>{
  await vpn.adminLogin(page);await page.locator('nav [data-tab=plans]').click();
  const form=page.locator('#plans form');await form.locator('[name=name]').fill('Browser lifecycle plan');
  await form.locator('[name=price_cents]').fill('-1');await form.locator('button').click();
  expect(await form.locator('[name=price_cents]').evaluate(x=>x.validity.rangeUnderflow)).toBe(true);
  expect((await vpn.get('/api/state')).plans).toHaveLength(0);
  await form.locator('[name=price_cents]').fill('500');await vpn.submit(page,'#plans form','/api/plans');
  const row=page.locator('#planRows .entry').filter({hasText:'Browser lifecycle plan'});await expect(row).toBeVisible();
  const uid=(await vpn.post('/api/users',{email:'plan@fixture.example'})).id;
  const token=(await vpn.post('/api/customer-token',{id:uid})).token;
  expect((await vpn.get('/api/customer/state',token)).plans).toHaveLength(1);
  await row.locator('button').click();await expect.poll(async()=> (await vpn.get('/api/customer/state',token)).plans.length).toBe(0);
  await row.locator('button').click();await expect.poll(async()=> (await vpn.get('/api/customer/state',token)).plans.length).toBe(1);
});

test('BILLING-01 manual receipt, idempotency, renewal and subscription cancellation',async({page,vpn})=>{
  const s=await vpn.seed({pay:false});await vpn.adminLogin(page);await page.locator('nav [data-tab=receipts]').click();
  async function receipt(reference,amount='500',status=200){
    const f=page.locator('#receipts form');await f.locator('[name=user_id]').selectOption(s.uid);await f.locator('[name=plan_id]').selectOption(s.pid);
    await f.locator('[name=reference]').fill(reference);await f.locator('[name=amount_cents]').fill(amount);
    return vpn.submit(page,'#receipts form','/api/receipt',status);
  }
  const first=await receipt('browser-paid');await expect(page.locator('#receiptRows')).toContainText('browser-paid');
  await receipt('browser-paid');let state=await vpn.get('/api/state');expect(state.receipts).toHaveLength(1);expect(state.subscriptions[0].expires).toBe(first.expires);
  const second=await receipt('browser-renewal');expect(second.expires).toBe(first.expires+30*86400);
  await receipt('browser-wrong-amount','501',400);expect((await vpn.get('/api/state')).receipts).toHaveLength(2);
  await page.locator('nav [data-tab=users]').click();
  await page.locator('#userRows .entry').filter({hasText:s.email}).getByRole('button',{name:'\u53d6\u6d88\u8ba2\u9605',exact:true}).click();
  await expect.poll(async()=> (await vpn.get('/api/state')).subscriptions.length).toBe(0);
  expect((await vpn.get('/api/customer/state',s.token)).active).toBe(false);
});

test('DEVICE-01 admin enrollment, device cap, configuration, revoke and non-reused address',async({page,vpn})=>{
  const s=await vpn.seed({device_limit:1});await vpn.adminLogin(page);await page.locator('nav [data-tab=devices]').click();
  const f=page.locator('#devices form[data-api]');
  async function device(name,key,status=200){await f.locator('[name=user_id]').selectOption(s.uid);await f.locator('[name=name]').fill(name);await f.locator('[name=public_key]').fill(key);return vpn.submit(page,'#devices form[data-api]','/api/device',status);}
  const first=await device('Admin phone',CLIENT);await expect(page.locator('#deviceRows')).toContainText('Admin phone');
  await device('Too many',CLIENT2,409);expect((await vpn.get('/api/state')).devices).toHaveLength(1);
  const config=page.locator('#configForm');await config.locator('[name=id]').selectOption(first.id);await config.locator('[name=server_key]').fill(KEY);await config.locator('[name=endpoint]').fill(NODE.endpoint);
  await vpn.submit(page,'#configForm','/api/config');await expect(page.locator('#configOut')).toContainText('Address = 10.66.0.2/32');
  await page.locator('#deviceRows .entry').filter({hasText:'Admin phone'}).locator('button').click();
  await expect.poll(async()=> (await vpn.get('/api/desired')).peers.length).toBe(0);
  await device('Replacement',CLIENT2);await expect(page.locator('#deviceRows')).toContainText('10.66.0.3/32');
});

test('NODE-01 node registration, imported observation, staleness and enable state',async({page,vpn})=>{
  await vpn.adminLogin(page);await page.locator('nav [data-tab=nodes]').click();
  const f=page.locator('#nodes form[data-api]');
  for(const [name,value] of Object.entries(NODE))await f.locator('[name='+name+']').fill(String(value));
  const result=await vpn.submit(page,'#nodes form[data-api]','/api/nodes');await expect(page.locator('#nodeRows')).toContainText(NODE.endpoint);
  const now=Math.floor(Date.now()/1000);vpn.sql('UPDATE nodes SET created=? WHERE id=?',[now-2000,result.id]);
  const obs=page.locator('#nodeObservation');await obs.locator('[name=id]').fill('fixture-observation');await obs.locator('[name=node_id]').selectOption(result.id);
  await obs.locator('[name=observed]').fill(String(now-1001));await obs.locator('[name=status]').selectOption('reachable');await obs.locator('[name=source]').selectOption('fixture');
  await vpn.submit(page,'#nodeObservation','/api/node-observation');expect((await vpn.get('/api/state')).nodes[0].last_imported_observation).toBeNull();
  await obs.locator('[name=id]').fill('operator-observation');await obs.locator('[name=node_id]').selectOption(result.id);await obs.locator('[name=observed]').fill(String(now-1001));
  await obs.locator('[name=status]').selectOption('reachable');await obs.locator('[name=source]').selectOption('operator-import');await vpn.submit(page,'#nodeObservation','/api/node-observation');
  await expect(page.locator('#nodeRows')).toContainText('reachable');const node=(await vpn.get('/api/state')).nodes[0];expect(node.observation_stale).toBe(true);expect(node.live_status).toBe('unknown');
  await page.locator('#nodeRows button').click();await expect.poll(async()=> (await vpn.get('/api/state')).nodes[0].enabled).toBe(0);
});

test('USAGE-01 fixture isolation, imported quota and desired-state download',async({page,vpn})=>{
  const s=await vpn.seed();const did=(await vpn.post('/api/device',{user_id:s.uid,name:'Metered phone',public_key:CLIENT})).id;
  const now=Math.floor(Date.now()/1000);vpn.sql('UPDATE devices SET created=?',[now-120]);vpn.sql('UPDATE subscriptions SET expires=?',[now+30*86400-120]);
  await vpn.adminLogin(page);await page.locator('nav [data-tab=usage]').click();
  async function interval(id,source){const f=page.locator('#usageForm');for(const [name,value] of Object.entries({id,start:now-10,end:now-1,rx:1000000000,tx:0}))await f.locator('[name='+name+']').fill(String(value));await f.locator('[name=device_id]').selectOption(did);await f.locator('[name=source]').selectOption(source);await vpn.submit(page,'#usageForm','/api/usage-import');}
  await interval('fixture-usage','fixture');expect((await vpn.get('/api/desired')).peers).toHaveLength(1);
  await interval('imported-usage','operator-import');await expect(page.locator('#usageRows')).toContainText('1.00 GB');expect((await vpn.get('/api/desired')).peers).toHaveLength(0);
  await page.locator('nav [data-tab=devices]').click();const pending=page.waitForEvent('download');await page.locator('#export').click();
  const fs=require('node:fs');const desired=JSON.parse(fs.readFileSync(await (await pending).path(),'utf8'));
  expect(desired.applied).toBe(false);expect(desired.peers).toHaveLength(0);
  await vpn.post('/api/config',{id:did,server_key:KEY,endpoint:NODE.endpoint},vpn.admin,400);
});

test('ACCOUNTING-01 currency-separated expenses, idempotency and recorded net',async({page,vpn})=>{
  await vpn.seed();await vpn.adminLogin(page);await page.locator('nav [data-tab=business]').click();const now=Math.floor(Date.now()/1000)-1;
  async function expense(reference,currency,amount){const f=page.locator('#business form');for(const [name,value] of Object.entries({reference,category:'Hosting fixture',amount_cents:amount,created:now}))await f.locator('[name='+name+']').fill(String(value));await f.locator('[name=currency]').selectOption(currency);await vpn.submit(page,'#business form','/api/expense');}
  await expense('nzd-cost','NZD',120);await expense('nzd-cost','NZD',120);await expense('usd-cost','USD',50);
  await expect(page.locator('#expenseRows .entry')).toHaveCount(2);await expect(page.locator('#businessRows')).toContainText('3.80');
  const accounting=(await vpn.get('/api/state')).accounting;expect(accounting.currencies.NZD.recorded_net_cents).toBe(380);expect(accounting.currencies.USD.recorded_net_cents).toBe(-50);expect(accounting.fx_applied).toBe(false);
});

test('RENEWAL-01 renewal queue review persists and updates at the next threshold',async({page,vpn})=>{
  const s=await vpn.seed();const now=Math.floor(Date.now()/1000);vpn.sql('UPDATE subscriptions SET expires=?',[now+6*86400]);
  await vpn.adminLogin(page);await page.locator('nav [data-tab=business]').click();await expect(page.locator('#reminderRows .entry')).toHaveCount(1);
  await page.locator('#reminderRows button').click();await expect(page.locator('#reminderRows .entry')).toHaveCount(0);
  expect((await vpn.get('/api/state')).reminders).toHaveLength(0);
  vpn.sql('UPDATE subscriptions SET expires=?',[now+2*86400]);await page.locator('#refresh').click();await expect(page.locator('#reminderRows .entry')).toHaveCount(1);
  const reminder=(await vpn.get('/api/state')).reminders[0];expect(reminder.threshold_days).toBe(3);expect(reminder.sent).toBe(false);
});

test('AUDIT-01 persisted actions are visible and mobile panels do not overflow',async({page,vpn})=>{
  await vpn.seed();await vpn.adminLogin(page);await page.locator('nav [data-tab=audit]').click();await expect(page.locator('#auditRows')).toContainText('receipt.record_manual');
  for(const panel of ['users','plans','receipts','devices','usage','nodes','business','privacy','audit']){
    await page.locator('nav [data-tab='+panel+']').click();await expect(page.locator('#'+panel)).toBeVisible();
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  }
});
