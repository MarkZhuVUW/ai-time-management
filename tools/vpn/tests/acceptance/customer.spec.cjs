const {test,expect,KEY,CLIENT,CLIENT2,NODE}=require('./fixtures.cjs');
const fs=require('node:fs');

test('CUSTOMER-01 account isolation, admin denial and exact-token logout',async({page,vpn})=>{
  const s=await vpn.seed();await vpn.post('/api/users',{email:'other-private@fixture.example'});
  await vpn.customerLogin(page,s.token);await expect(page.locator('#account')).toHaveText(s.email);
  await expect(page.locator('body')).not.toContainText('other-private@fixture.example');
  await vpn.get('/api/state',s.token,401);
  await page.locator('#logout').click();await expect(page.locator('#loginForm')).toBeVisible();
  await vpn.get('/api/customer/state',s.token,401);
});

test('CUSTOMER-02 proxy errors allow refresh and an expired session clears the displayed configuration',async({page,vpn})=>{
  const s=await vpn.seed();
  await vpn.customerLogin(page,s.token);
  await vpn.enroll(page);
  await expect(page.locator('#qrBox')).toBeVisible();
  const proxy=status=>route=>route.fulfill({status,contentType:'text/html',body:'<html>synthetic error</html>'});
  await page.route('**/api/customer/state',proxy(502),{times:1});
  await page.locator('#refresh').click();
  await expect(page.locator('#message')).toContainText('刷新重试');
  await expect(page.locator('#workspace')).toBeVisible();
  await expect(page.locator('#configForm button')).toBeDisabled();
  await expect(page.locator('#qrBox')).toBeHidden();
  await page.locator('#refresh').click();
  await expect(page.locator('#configForm button')).toBeEnabled();
  await vpn.submit(page,'#configForm','/api/customer/config');
  await expect(page.locator('#qrBox')).toBeVisible();
  await page.route('**/api/customer/export',proxy(401),{times:1});
  await page.locator('#exportPersonal').click();
  await expect(page.locator('#loginForm')).toBeVisible();
  await expect(page.locator('#workspace')).toBeHidden();
  await expect(page.locator('#message')).toContainText('重新登录');
  await expect(page.locator('#config')).toHaveText('');
  expect(await page.locator('#qrImage').getAttribute('src')).toBeNull();
  await page.route('**/api/account/login',proxy(503),{times:1});
  await page.locator('#passwordLogin [name=email]').fill(s.email);
  await page.locator('#passwordLogin [name=password]').fill('synthetic login only');
  await page.locator('#passwordLogin button').click();
  await expect(page.locator('#message')).toContainText('稍后重新登录');
  await expect(page.locator('#passwordLogin [name=password]')).toHaveValue('');
  await page.locator('#token').fill(s.token);
  await page.locator('#loginForm button').click();
  await expect(page.locator('#workspace')).toBeVisible();
  await vpn.submit(page,'#configForm','/api/customer/config');
  await expect(page.locator('#configNotice')).toContainText('仅为模板');
  await expect(page.locator('#downloadConfig')).toBeHidden();
});

test('ACCOUNT-01 invitation, single-use redemption, password login and reset invalidate old access',async({page,context,vpn})=>{
  const email='invited@fixture.example',password='fixture original password',newPassword='fixture replacement password';
  await vpn.adminLogin(page);const codeForm=page.locator('#accountCode');await codeForm.locator('[name=email]').fill(email);await codeForm.locator('[name=purpose]').selectOption('invite');
  const invitation=await vpn.submit(page,'#accountCode','/api/account/code');expect(invitation.sent).toBe(false);
  const customer=await context.newPage();await customer.goto(vpn.origin+'/customer');
  await customer.locator('#redeemCode [name=code]').fill(invitation.code);await customer.locator('#redeemCode [name=password]').fill(password);await vpn.submit(customer,'#redeemCode','/api/account/redeem');
  await customer.locator('#redeemCode [name=code]').fill(invitation.code);await customer.locator('#redeemCode [name=password]').fill(password);await vpn.submit(customer,'#redeemCode','/api/account/redeem',400);
  await customer.locator('#passwordLogin [name=email]').fill(email);await customer.locator('#passwordLogin [name=password]').fill(password);
  const session=await vpn.submit(customer,'#passwordLogin','/api/account/login');await expect(customer.locator('#account')).toHaveText(email);
  await codeForm.locator('[name=email]').fill(email);await codeForm.locator('[name=purpose]').selectOption('reset');const reset=await vpn.submit(page,'#accountCode','/api/account/code');
  const recovery=await context.newPage();await recovery.goto(vpn.origin+'/customer');await recovery.locator('#redeemCode [name=code]').fill(reset.code);await recovery.locator('#redeemCode [name=password]').fill(newPassword);await vpn.submit(recovery,'#redeemCode','/api/account/redeem');
  await vpn.get('/api/customer/state',session.token,401);
  await recovery.locator('#passwordLogin [name=email]').fill(email);await recovery.locator('#passwordLogin [name=password]').fill(password);await vpn.submit(recovery,'#passwordLogin','/api/account/login',400);
  await recovery.locator('#passwordLogin [name=email]').fill(email);await recovery.locator('#passwordLogin [name=password]').fill(newPassword);await vpn.submit(recovery,'#passwordLogin','/api/account/login');await expect(recovery.locator('#account')).toHaveText(email);
});

test('ONBOARD-01 locally generated key, automatic QR and exact config download without key egress',async({page,vpn})=>{
  const s=await vpn.seed();const requests=[];page.on('request',r=>{if(r.postData())requests.push(r.postData());});
  await vpn.customerLogin(page,s.token);await vpn.enroll(page);await expect(page.locator('#qrBox')).toBeVisible();
  expect(await page.locator('#configForm input').count()).toBe(0);
  const config=await page.locator('#config').textContent();expect(config).toContain('Endpoint = '+NODE.endpoint);expect(config).toContain('PublicKey = '+KEY);
  const secret=config.match(/PrivateKey = ([A-Za-z0-9+/=]{44})/)[1];expect(requests.every(x=>!x.includes(secret))).toBe(true);
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain(secret);
  const pending=page.waitForEvent('download');await page.locator('#downloadConfig').click();expect(fs.readFileSync(await (await pending).path(),'utf8')).toBe(config);
  await page.locator('#clearKey').click();await expect(page.locator('#qrBox')).toBeHidden();await expect(page.locator('#config')).toHaveText('');
  await vpn.submit(page,'#configForm','/api/customer/config');
  await expect(page.locator('#config')).toContainText('<LOCAL_PRIVATE_KEY>');
  await expect(page.locator('#configNotice')).toContainText('仅为模板');
  await expect(page.locator('#message')).not.toContainText('操作成功');
  await expect(page.locator('#qrBox')).toBeHidden();
  await expect(page.locator('#downloadConfig')).toBeHidden();
  await page.locator('#refresh').click();
  await expect(page.locator('#configNotice')).toBeHidden();
  await expect(page.locator('#config')).toHaveText('');
});

test('ONBOARD-02 missing, disabled and ambiguous gateway states cannot issue a customer config',async({page,vpn})=>{
  const s=await vpn.seed({node:false});await vpn.customerLogin(page,s.token);const did=await vpn.enroll(page);
  await expect(page.locator('#configForm button')).toBeDisabled();await expect(page.locator('#qrBox')).toBeHidden();await vpn.post('/api/customer/config',{id:did},s.token,409);
  const nid=(await vpn.post('/api/nodes',NODE)).id;await page.locator('#refresh').click();await expect(page.locator('#configForm button')).toBeEnabled();
  await vpn.submit(page,'#configForm','/api/customer/config');await expect(page.locator('#qrBox')).toBeVisible();
  await vpn.post('/api/node-enabled',{id:nid,enabled:false});await page.locator('#refresh').click();await expect(page.locator('#configForm button')).toBeDisabled();await expect(page.locator('#qrBox')).toBeHidden();
  await vpn.post('/api/node-enabled',{id:nid,enabled:true});await vpn.post('/api/nodes',{...NODE,name:'Ambiguous fixture',endpoint:'192.0.2.2:51820',public_key:CLIENT});
  await page.locator('#refresh').click();await expect(page.locator('#configForm button')).toBeDisabled();await vpn.post('/api/customer/config',{id:did},s.token,409);
});

test('DEVICE-02 customer cap, revocation and replacement are persisted',async({page,vpn})=>{
  const s=await vpn.seed({device_limit:1});await vpn.customerLogin(page,s.token);const did=await vpn.enroll(page,'First phone');await expect(page.locator('#qrBox')).toBeVisible();
  await page.locator('#deviceForm [name=name]').fill('Excess phone');await page.locator('#generateKey').click();await vpn.submit(page,'#deviceForm','/api/customer/device',409);
  expect((await vpn.get('/api/customer/state',s.token)).devices).toHaveLength(1);
  await page.locator('#devices .entry').filter({hasText:'First phone'}).locator('button').click();await expect(page.locator('#qrBox')).toBeHidden();
  await expect.poll(async()=> (await vpn.get('/api/desired')).peers.length).toBe(0);await vpn.post('/api/customer/config',{id:did},s.token,400);
  await vpn.enroll(page,'Replacement phone');await expect(page.locator('#qrBox')).toBeVisible();await expect(page.locator('#config')).toContainText('10.66.0.3/32');
});

for(const condition of ['expired','cancelled','quota'])test('ENTITLEMENT-'+condition+' blocks configuration and removes the desired peer',async({page,vpn})=>{
  const s=await vpn.seed();await vpn.customerLogin(page,s.token);const did=await vpn.enroll(page);await expect(page.locator('#qrBox')).toBeVisible();
  const now=Math.floor(Date.now()/1000);
  if(condition==='expired')vpn.sql('UPDATE subscriptions SET expires=?',[now-1]);
  if(condition==='cancelled')await vpn.post('/api/cancel',{id:s.uid});
  if(condition==='quota'){
    vpn.sql('UPDATE devices SET created=?',[now-120]);vpn.sql('UPDATE subscriptions SET expires=?',[now+30*86400-120]);
    await vpn.post('/api/usage-import',{id:'measured-quota',device_id:did,start:now-10,end:now-1,rx:1000000000,tx:0,source:'operator-import'});
  }
  await page.locator('#refresh').click();await expect(page.locator('#configForm button')).toBeDisabled();await expect(page.locator('#qrBox')).toBeHidden();
  await vpn.post('/api/customer/config',{id:did},s.token,400);expect((await vpn.get('/api/desired')).peers).toHaveLength(0);
});

test('PRIVACY-01 personal export, deduplicated requests and operator review',async({page,context,vpn})=>{
  const s=await vpn.seed();await vpn.post('/api/users',{email:'excluded-private@fixture.example'});await vpn.customerLogin(page,s.token);
  const pending=page.waitForEvent('download');await page.locator('#exportPersonal').click();const exported=JSON.parse(fs.readFileSync(await (await pending).path(),'utf8'));
  expect(exported.account.email).toBe(s.email);expect(JSON.stringify(exported)).not.toContain('excluded-private@fixture.example');expect(JSON.stringify(exported)).not.toContain(s.token);
  await page.locator('#privacyForm [name=kind]').selectOption('support');const first=await vpn.submit(page,'#privacyForm','/api/customer/privacy');
  await vpn.submit(page,'#privacyForm','/api/customer/privacy');await expect(page.locator('#privacyCases .entry')).toHaveCount(1);
  const admin=await context.newPage();await vpn.adminLogin(admin);await admin.locator('nav [data-tab=privacy]').click();
  await admin.locator('#privacyRows .entry').filter({hasText:'support'}).getByRole('button',{name:'\u6807\u8bb0\u5df2\u5ba1\u9605',exact:true}).click();
  await expect.poll(async()=> (await vpn.get('/api/state')).privacy_cases.find(x=>x.id===first.id).status).toBe('reviewed');
  await page.locator('#refresh').click();await expect(page.locator('#privacyCases')).toContainText('reviewed');
});

test('PRIVACY-02 explicit closure revokes account access and devices while retaining receipts',async({page,context,vpn})=>{
  const s=await vpn.seed();await vpn.customerLogin(page,s.token);await vpn.enroll(page);await expect(page.locator('#qrBox')).toBeVisible();
  await page.locator('#privacyForm [name=kind]').selectOption('closure');await vpn.submit(page,'#privacyForm','/api/customer/privacy');
  const admin=await context.newPage();await vpn.adminLogin(admin);await admin.locator('nav [data-tab=privacy]').click();admin.once('dialog',dialog=>dialog.accept());
  await admin.locator('#privacyRows .entry').filter({hasText:'closure'}).getByRole('button',{name:'\u5173\u95ed\u8d26\u6237',exact:true}).click();
  await expect.poll(async()=> (await vpn.get('/api/state')).users[0].enabled).toBe(0);
  await page.locator('#refresh').click();await expect(page.locator('#qrBox')).toBeHidden();await expect(page.locator('#loginForm')).toBeVisible();
  await vpn.get('/api/customer/state',s.token,401);const state=await vpn.get('/api/state');expect(state.receipts).toHaveLength(1);expect(state.devices[0].enabled).toBe(0);expect((await vpn.get('/api/desired')).peers).toHaveLength(0);
});

test('SESSION-01 administrator token revocation returns the customer to login and clears private output',async({page,vpn})=>{
  const s=await vpn.seed();await vpn.customerLogin(page,s.token);await vpn.enroll(page);await expect(page.locator('#qrBox')).toBeVisible();
  await vpn.post('/api/customer-token-revoke',{id:s.uid});await page.locator('#refresh').click();await expect(page.locator('#loginForm')).toBeVisible();await expect(page.locator('#qrBox')).toBeHidden();
});

test('SANDBOX-01 missing provider keeps payment controls disabled',async({page,vpn})=>{
  const s=await vpn.seed();await vpn.customerLogin(page,s.token);await expect(page.locator('#plans button')).toHaveCount(0);await expect(page.locator('#checkoutLink')).toBeHidden();
  await vpn.post('/api/customer/checkout',{plan_id:s.pid},s.token,400);expect((await vpn.get('/api/state')).sandbox_orders).toHaveLength(0);
});
