const {chromium}=require('playwright');
const {execFileSync,spawn}=require('node:child_process');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const origin='http://127.0.0.1:8791',admin=process.env.VPN_ADMIN_TOKEN,clientNS=process.env.VPN_LAB_CLIENT_NS;
const delay=ms=>new Promise(r=>setTimeout(r,ms)),results=[];
async function api(route,data,token=admin,expected=200){const r=await fetch(origin+route,{method:data===undefined?'GET':'POST',headers:{Authorization:'Bearer '+token,Origin:origin,...(data===undefined?{}:{'Content-Type':'application/json'})},...(data===undefined?{}:{body:JSON.stringify(data)})});const body=await r.json();assert.equal(r.status,expected,route+' '+JSON.stringify(body));return body;}
async function until(fn){for(let i=0;i<80;i++){try{if(await fn())return;}catch{}await delay(100);}throw Error('Gateway state did not converge');}
function sql(statement,args=[]){execFileSync('python3',['-c','import sqlite3,sys,json; c=sqlite3.connect(sys.argv[1]); c.execute(sys.argv[2],json.loads(sys.argv[3])); c.commit()',process.env.VPN_LAB_DB,statement,JSON.stringify(args)]);}
function installClient(config){
  const file=path.join(process.env.VPN_LAB_WORK,'client.conf');fs.writeFileSync(file,config,{mode:0o600});
  try{execFileSync('ip',['-n',clientNS,'link','del','wg-client'],{stdio:'ignore'});}catch{}
  execFileSync('ip',['-n',clientNS,'link','add','wg-client','type','wireguard']);
  const stripped=path.join(process.env.VPN_LAB_WORK,'client-kernel.conf');fs.writeFileSync(stripped,execFileSync('wg-quick',['strip',file]),{mode:0o600});
  execFileSync('ip',['netns','exec',clientNS,'wg','setconf','wg-client',stripped]);
  const address=config.match(/^Address = (.+)$/m)[1];execFileSync('ip',['-n',clientNS,'addr','add',address,'dev','wg-client']);
  execFileSync('ip',['-n',clientNS,'link','set','wg-client','up']);execFileSync('ip',['-n',clientNS,'route','add','10.66.0.0/24','dev','wg-client']);
  execFileSync('ip',['-n',clientNS,'-6','route','replace','::/0','dev','wg-client']);return address.split('/')[0];
}
function connected(address,yes=true){return JSON.parse(execFileSync('ip',['netns','exec',clientNS,'node',path.resolve('tests/connected_browser.cjs'),process.env.VPN_LAB_NONCE,address,typeof yes==='string'?yes:yes?'connected':'blocked'],{encoding:'utf8',timeout:15000}));}
async function check(id,fn){await fn();results.push({id,status:'passed'});console.log(id+' passed');}
async function main(){
  await until(async()=>{const r=await fetch(origin+'/api/health',{headers:{Authorization:'Bearer '+admin}});return r.ok;});
  const uid=(await api('/api/users',{email:'kernel-browser@fixture.example'})).id;
  const pid=(await api('/api/plans',{name:'Kernel browser fixture',price_cents:0,currency:'NZD',days:30,quota_gb:1,device_limit:2})).id;
  await api('/api/receipt',{reference:'synthetic-kernel-grant',user_id:uid,plan_id:pid,amount_cents:0,currency:'NZD'});
  const nid=(await api('/api/nodes',{name:'Actual namespace kernel',region:'isolated lab',endpoint:'192.0.2.1:51820',public_key:process.env.VPN_LAB_SERVER_KEY,capacity:20})).id;
  const token=(await api('/api/customer-token',{id:uid})).token;
  const browser=await chromium.launch({headless:true});
  try{
    const page=await browser.newPage({viewport:{width:390,height:844}});await page.goto(origin+'/customer');await page.locator('#token').fill(token);await page.locator('#loginForm button').click();await page.locator('#workspace').waitFor({state:'visible'});
    async function enroll(name){await page.locator('#deviceForm [name=name]').fill(name);await page.locator('#generateKey').click();await page.waitForFunction(()=>document.querySelector('#deviceForm [name=public_key]').value.length===44);await page.locator('#deviceForm button:not([type])').click();await page.locator('#qrBox').waitFor({state:'visible'});return page.locator('#config').textContent();}
    let config,address,did;
    await check('GATEWAY-01 browser enrollment applies a real peer and connects a second browser through WireGuard',async()=>{config=await enroll('Kernel phone');assert(config.includes('AllowedIPs = 0.0.0.0/0, ::/0'));address=installClient(config);assert.equal(connected(address).connected,true);await until(async()=> (await api('/api/customer/state',undefined,token)).gateway.peers.some(p=>p.connected));const state=await api('/api/customer/state',undefined,token);did=state.devices[0].id;assert(state.usage.gateway_bytes>0);assert(state.usage.enforced);await page.locator('#refresh').click();await page.locator('#productRows').filter({hasText:'海外出口 · 节点已同步'}).waitFor();await page.locator('#subscription').filter({hasText:'节点执行中'}).waitFor();await page.locator('#gatewayMode').filter({hasText:'\u8282\u70b9\u5df2\u540c\u6b65'}).waitFor();});
    await check('GATEWAY-02 browser revocation stops the connected browser and replacement reconnects',async()=>{await page.locator('#devices .entry').filter({hasText:'Kernel phone'}).locator('button').click();await until(async()=> (await api('/api/customer/state',undefined,token)).gateway.peers.length===0);connected(address,false);config=await enroll('Replacement kernel phone');address=installClient(config);assert.equal(connected(address).connected,true);did=(await api('/api/customer/state',undefined,token)).devices.find(d=>d.enabled).id;});
    await check('GATEWAY-03 node disable and enable enforce actual connectivity',async()=>{await api('/api/node-enabled',{id:nid,enabled:false});connected(address,false);await api('/api/node-enabled',{id:nid,enabled:true});address=installClient(config);assert.equal(connected(address).connected,true);});
    await check('GATEWAY-04 expiry and renewal stop and restore actual browsing',async()=>{sql('UPDATE subscriptions SET expires=? WHERE user_id=?',[Math.floor(Date.now()/1000)-1,uid]);await until(async()=> (await api('/api/customer/state',undefined,token)).gateway.peers.length===0);connected(address,false);await api('/api/receipt',{reference:'synthetic-kernel-renewal',user_id:uid,plan_id:pid,amount_cents:0,currency:'NZD'});address=installClient(config);assert.equal(connected(address).connected,true);});
    await check('GATEWAY-05 measured counter quota stops actual traffic',async()=>{await api('/api/gateway-sync',{});const usage=(await api('/api/customer/state',undefined,token)).usage;sql('UPDATE plans SET quota_bytes=? WHERE id=?',[(usage.gateway_bytes||0)+1024,pid]);connected(address,'traffic');await until(async()=>{const s=await api('/api/customer/state',undefined,token);return s.usage.quota_exceeded&&s.gateway.peers.length===0;});connected(address,false);sql('UPDATE plans SET quota_bytes=1000000000 WHERE id=?',[pid]);await api('/api/gateway-sync',{});});
    await check('GATEWAY-06 missing application heartbeat fails closed and recovers from final measured counters',async()=>{
      execFileSync('kill',[process.env.VPN_LAB_APP_PID]);await delay(12000);
      execFileSync('/usr/bin/python3',['-I',path.resolve('deploy/peer_agent.py'),'--acceptance','--watchdog']);assert.equal(execFileSync('wg',['show','wg-accept','peers'],{encoding:'utf8'}).trim(),'');connected(address,false);
      const log=fs.openSync(path.join(process.env.VPN_LAB_WORK,'restart.log'),'a');spawn('python3',['-m','control.server','--db',process.env.VPN_LAB_DB,'--port','8791'],{env:{...process.env,VPN_GATEWAY_ENABLED:'1',VPN_GATEWAY_HELPER:'/usr/local/sbin/vpn-accept-agent'},stdio:['ignore',log,log]}).unref();fs.closeSync(log);
      await until(async()=> (await api('/api/customer/state',undefined,token)).gateway.available);await api('/api/gateway-sync',{});address=installClient(config);assert.equal(connected(address).connected,true);
    });
    await check('GATEWAY-08 unexpected peer loss blocks browsing until explicit browser review',async()=>{
      const before=await api('/api/customer/state',undefined,token),actualPeers=execFileSync('wg',['show','wg-accept','peers'],{encoding:'utf8'}).trim().split(/\s+/);
      assert.equal(actualPeers.length,1);const pub=actualPeers[0];assert.match(pub,/^[A-Za-z0-9+/]{43}=$/);
      execFileSync('wg',['set','wg-accept','peer',pub,'remove']);
      await until(async()=>{const s=await api('/api/customer/state',undefined,token);return s.usage.usage_uncertain&&s.gateway.peers.length===0;});
      connected(address,false);
      const operator=await browser.newPage({viewport:{width:390,height:844}});await operator.goto(origin);
      await operator.locator('#token').fill(admin);await operator.locator('#loginForm button').click();await operator.locator('#workspace').waitFor({state:'visible'});
      await operator.locator('nav button[data-tab=usage]').click();
      operator.once('dialog',dialog=>dialog.accept());
      const [reviewed]=await Promise.all([
        operator.waitForResponse(r=>r.url()===origin+'/api/usage-gap-acknowledge'&&r.request().method()==='POST'),
        operator.locator('#usageRows .entry').filter({hasText:'kernel-browser@fixture.example'}).getByRole('button',{name:'核对并恢复'}).click()
      ]);
      assert.equal(reviewed.status(),200);
      await until(async()=>{const s=await api('/api/customer/state',undefined,token);return !s.usage.usage_uncertain&&s.gateway.peers.some(p=>p.id===did);});
      address=installClient(config);assert.equal(connected(address).connected,true);
      const after=await api('/api/customer/state',undefined,token);assert.equal(after.usage.measurement_complete,false);assert(after.usage.gateway_bytes>=before.usage.gateway_bytes);
      await operator.close();
    });
    await check('GATEWAY-07 cross-account response excludes other peer identifiers',async()=>{const other=(await api('/api/users',{email:'isolated-other@fixture.example'})).id;await api('/api/receipt',{reference:'synthetic-other-grant',user_id:other,plan_id:pid,amount_cents:0,currency:'NZD'});const key=Buffer.from(Array.from({length:32},(_,i)=>i+5)).toString('base64');const otherDevice=(await api('/api/device',{user_id:other,name:'Other isolated device',public_key:key})).id;const own=await api('/api/customer/state',undefined,token);assert(own.gateway.peers.every(p=>p.id!==otherDevice));const revoke=await api('/api/customer/revoke',{id:did},token);assert(revoke.gateway.peers.every(p=>p.id!==otherDevice));});
  }finally{await browser.close();}
  fs.mkdirSync('test-results',{recursive:true});fs.writeFileSync('test-results/gateway-lab.json',JSON.stringify({scope:'actual isolated application/helper/kernel and connected browser; no OCI or mainland claim',results},null,2));
}
main().catch(e=>{console.error(e);process.exitCode=1;});
