// Initial empty OCI gateway: real UI/key/config, real full-tunnel client and outside browser.
const {chromium}=require('playwright'),{execFileSync}=require('node:child_process');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path'),assert=require('node:assert/strict');
const origin='http://127.0.0.1:8788',admin=process.env.VPN_LIVE_ADMIN_TOKEN,address=process.env.VPN_LIVE_PUBLIC_IP;
const namespace='vpn-outside-'+process.pid,iface='wg-outside',root=fs.mkdtempSync(path.join(os.tmpdir(),'vpn-outside-'));
let phase='startup';
const pause=ms=>new Promise(r=>setTimeout(r,ms));let namespaceCreated=false,physicalInterface=false;
function sudo(args,options={}){return execFileSync('sudo',['-n',...args],{stdio:'pipe',...options});}
async function api(route,data,token=admin){
  const r=await fetch(origin+route,{method:data===undefined?'GET':'POST',headers:{Authorization:'Bearer '+token,Origin:origin,...(data===undefined?{}:{'Content-Type':'application/json'})},...(data===undefined?{}:{body:JSON.stringify(data)})});
  assert.equal(r.status,200,'Staged application response');return r.json();
}
async function until(fn){for(let i=0;i<60;i++){try{if(await fn())return;}catch{}await pause(250);}throw Error('Outside gateway convergence timeout');}
function installClient(config){
  assert(config.includes('Endpoint = '+address+':51820'));assert(config.includes('AllowedIPs = 0.0.0.0/0, ::/0'));
  const file=path.join(root,'client.conf'),stripped=path.join(root,'kernel.conf');
  fs.writeFileSync(file,config,{mode:0o600});fs.writeFileSync(stripped,execFileSync('wg-quick',['strip',file]),{mode:0o600});
  sudo(['ip','netns','add',namespace]);namespaceCreated=true;
  sudo(['mkdir','-p','/etc/netns/'+namespace]);
  sudo(['tee','/etc/netns/'+namespace+'/resolv.conf'],{input:'nameserver 1.1.1.1\n'});
  // The encrypted UDP socket stays in the physical namespace; the client has no alternate exit.
  sudo(['ip','link','add',iface,'type','wireguard']);physicalInterface=true;
  sudo(['ip','link','set',iface,'netns',namespace]);physicalInterface=false;
  sudo(['ip','-n',namespace,'link','set','lo','up']);
  sudo(['ip','netns','exec',namespace,'wg','setconf',iface,stripped]);
  const own=config.match(/^Address = (.+)$/m)[1];
  sudo(['ip','-n',namespace,'addr','add',own,'dev',iface]);
  sudo(['ip','-n',namespace,'link','set','dev',iface,'mtu','1380','up']);
  sudo(['ip','-n',namespace,'route','replace','default','dev',iface]);
  sudo(['ip','-n',namespace,'-6','route','replace','default','dev',iface]);
  const routes=sudo(['ip','-n',namespace,'route','show','default'],{encoding:'utf8'});assert.match(routes,/dev wg-outside/);
}
function connected(yes){
  return JSON.parse(sudo(['ip','netns','exec',namespace,'env','PLAYWRIGHT_BROWSERS_PATH='+process.env.PLAYWRIGHT_BROWSERS_PATH,
    'VPN_LIVE_PUBLIC_IP='+address,process.execPath,path.resolve('tests/external_connected.cjs'),yes?'connected':'blocked'],{encoding:'utf8',timeout:25000}));
}
(async()=>{
  const results=[];let browser;
  try{
    await until(async()=>Boolean(await api('/api/health')));
    phase='staged-account';const uid=(await api('/api/users',{email:'outside-acceptance@fixture.example'})).id;
    const plan=(await api('/api/plans',{name:'Disposable external acceptance',price_cents:0,currency:'NZD',days:1,quota_gb:1,device_limit:1})).id;
    await api('/api/receipt',{reference:'synthetic-zero-price-acceptance',user_id:uid,plan_id:plan,amount_cents:0,currency:'NZD'});
    await api('/api/nodes',{name:'Verified real Sydney gateway',region:'AU',endpoint:address+':51820',public_key:process.env.VPN_LIVE_SERVER_KEY,capacity:253});
    const token=(await api('/api/customer-token',{id:uid})).token;
    browser=await chromium.launch({headless:true});const page=await browser.newPage({viewport:{width:390,height:844}});
    phase='browser-enrollment';await page.goto(origin+'/customer');await page.locator('#token').fill(token);await page.locator('#loginForm button').click();await page.locator('#workspace').waitFor({state:'visible'});
    await page.locator('#deviceForm [name=name]').fill('Outside runner client');await page.locator('#generateKey').click();
    await page.waitForFunction(()=>document.querySelector('#deviceForm [name=public_key]').value.length===44);
    await page.locator('#deviceForm button:not([type])').click();await page.locator('#qrBox').waitFor({state:'visible'});
    const config=await page.locator('#config').textContent();phase='native-client-import';installClient(config);
    await until(async()=> (await api('/api/customer/state',undefined,token)).gateway.available);
    // Independent DNS lookup must cross the full tunnel before the browser navigation.
    phase='tunnel-dns';assert(sudo(['ip','netns','exec',namespace,'getent','ahostsv4','www.cloudflare.com'],{encoding:'utf8',timeout:20000}).trim());
    phase='outside-https-egress';assert.equal(connected(true).verified_egress,address);
    phase='measured-handshake';await until(async()=>{const s=await api('/api/customer/state',undefined,token);return s.usage.gateway_bytes>0&&s.gateway.peers.some(p=>p.connected);});
    results.push({id:'OUTSIDE-01',status:'passed',checks:['browser-local key and actual enrollment','real kernel import','DNS through tunnel','trusted HTTPS browsing','OCI egress IP','handshake and measured counters']});
    phase='ipv6-fail-closed';const ipv6=sudo(['ip','netns','exec',namespace,'python3','-c',
      'import socket; s=socket.socket(socket.AF_INET6); s.settimeout(4)\ntry: s.connect(("2606:4700:4700::1111",443)); print("connected")\nexcept OSError: print("blocked")\nfinally: s.close()'],{encoding:'utf8',timeout:10000}).trim();
    assert.equal(ipv6,'blocked');results.push({id:'OUTSIDE-02',status:'passed',checks:['IPv6 default confined to WireGuard','actual IPv6 TCP fails closed']});
    phase='browser-revocation';await page.locator('#devices .entry').filter({hasText:'Outside runner client'}).locator('button').click();
    await until(async()=> (await api('/api/customer/state',undefined,token)).gateway.peers.length===0);
    phase='revoked-outside-browser';assert.equal(connected(false).connected,false);results.push({id:'OUTSIDE-03',status:'passed',checks:['browser revocation','actual outside browsing blocked']});
    fs.mkdirSync('test-results',{recursive:true});
    fs.writeFileSync('test-results/external-gateway.json',JSON.stringify({revision:process.env.VPN_LIVE_REVISION,scope:'initial unused actual OCI gateway, disposable separate database and external Linux client; not native-phone or mainland acceptance',verified_egress:address,results},null,2));
    console.log('Actual OCI gateway: outside Chromium, DNS, IPv6 fail-closed and revocation passed');
  }finally{
    if(browser)await browser.close();
    if(physicalInterface)try{sudo(['ip','link','del',iface]);}catch{}
    if(namespaceCreated){
      try{const pids=sudo(['ip','netns','pids',namespace],{encoding:'utf8'}).trim().split(/\s+/).filter(Boolean);if(pids.length)sudo(['kill',...pids]);}catch{}
      try{sudo(['ip','netns','del',namespace]);}catch{}
      sudo(['rm','-rf','/etc/netns/'+namespace]);
    }
    fs.rmSync(root,{recursive:true,force:true});
  }
})().catch(()=>{console.error('VPN_OUTSIDE_CHECK_FAILED '+phase);process.exitCode=1;});
