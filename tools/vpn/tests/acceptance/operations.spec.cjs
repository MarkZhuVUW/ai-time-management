const {test,expect,ROOT}=require('./fixtures.cjs');
const fs=require('node:fs'),path=require('node:path');

test('RECOVERY-01 consistent backup, restored browser data and invalidated customer credentials',async({page,vpn})=>{
  const s=await vpn.seed();await vpn.customerLogin(page,s.token);
  const backup=path.join(vpn.dir,'backup.sqlite3'),restored=path.join(vpn.dir,'restored.sqlite3');
  const saved=vpn.cli('control.backup',['backup',vpn.db,backup]);expect(saved.sha256).toMatch(/^[a-f0-9]{64}$/);
  vpn.cli('control.backup',['restore',backup,restored,'--sha256',saved.sha256]);
  await vpn.restart(restored);await page.locator('#refresh').click();await expect(page.locator('#loginForm')).toBeVisible();
  await vpn.get('/api/customer/state',s.token,401);await vpn.adminLogin(page);await expect(page.locator('#userRows')).toContainText(s.email);
  expect((await vpn.get('/api/state')).receipts).toHaveLength(1);
  const replacement=(await vpn.post('/api/customer-token',{id:s.uid})).token;await vpn.customerLogin(page,replacement);await expect(page.locator('#subscription')).toContainText(s.plan.name);
});

test('RELEASE-01 verified release boots in a browser and staged rollback preserves the database',async({page,vpn})=>{
  const s=await vpn.seed();
  async function stage(letter){
    const archive=path.join(vpn.dir,letter+'.zip'),destination=path.join(vpn.dir,'release-'+letter);
    const build=vpn.cli('control.release',['--revision',letter.repeat(40),'--output',archive]);
    const verified=vpn.cli('control.release',['--verify',archive,'--sha256',build.sha256,'--stage',destination]);expect(verified.staged).toBe(true);
    // Install the exact pinned production QR dependency from this clean test install.
    const qr=path.join(destination,'node_modules','qrcode-generator');fs.mkdirSync(qr,{recursive:true});fs.copyFileSync(require.resolve('qrcode-generator/qrcode.js'),path.join(qr,'qrcode.js'));
    expect(fs.existsSync(path.join(destination,'vpn-local.sqlite3'))).toBe(false);return destination;
  }
  const oldRelease=await stage('a'),newRelease=await stage('b');
  for(const release of [oldRelease,newRelease,oldRelease]){
    await vpn.restart(vpn.db,release,true);await vpn.adminLogin(page);await expect(page.locator('#userRows')).toContainText(s.email);
    expect((await vpn.get('/api/state')).receipts).toHaveLength(1);await vpn.customerLogin(page,s.token);await expect(page.locator('#subscription')).toContainText(s.plan.name);
  }
});

test('HEALTH-01 authenticated local health and clean unavailable-data recovery',async({page,vpn})=>{
  await vpn.seed();await vpn.adminLogin(page);const health=await vpn.get('/api/health');expect(health.status).toBe('ok');expect(health.gateway_status).toBe('unknown');
  await vpn.get('/api/health','invalid',401);
  const saved=vpn.db+'.offline';fs.renameSync(vpn.db,saved);fs.mkdirSync(vpn.db);
  try{await page.locator('#refresh').click();await expect(page.locator('#message')).toContainText('Local data unavailable');await vpn.get('/api/health',vpn.admin,503);}
  finally{fs.rmdirSync(vpn.db);fs.renameSync(saved,vpn.db);}
  await page.locator('#refresh').click();await expect(page.locator('#userRows')).toContainText('customer@fixture.example');expect((await vpn.get('/api/health')).status).toBe('ok');
});
