// Real trusted public HTTPS, no production records or sensitive browser artifacts.
const {chromium,webkit}=require('playwright'),assert=require('node:assert/strict');
const {setTimeout:delay}=require('node:timers/promises');
let phase='inputs',lastHttpStatus=null,lastNetworkCode=null,layout=null;
(async()=>{
  const origin=process.env.VPN_LIVE_ORIGIN,token=process.env.VPN_LIVE_ADMIN_TOKEN,revision=process.env.VPN_LIVE_REVISION;
  assert.match(origin,/^https:\/\/vpn-(?:\d+-){3}\d+\.sslip\.io$/);assert.match(token,/^[A-Za-z0-9_-]{32,128}$/);assert.match(revision,/^[a-f0-9]{40}$/);
  phase='trusted-https-readiness';
  let ready=false;
  for(let i=0;i<45;i++){
    try{const r=await fetch(origin,{signal:AbortSignal.timeout(4000)});lastHttpStatus=r.status;if(r.ok){ready=true;break;}}
    catch(error){const code=error.cause?.code||error.code;lastNetworkCode=typeof code==='string'&&/^[A-Z0-9_]{1,60}$/.test(code)?code:null;}
    await delay(2000);
  }
  assert(ready,'Trusted HTTPS was not ready');
  for(const [name,type] of Object.entries({chromium,webkit})){
    phase=name+'-launch';const browser=await type.launch({headless:true});
    try{
      const context=await browser.newContext({viewport:{width:390,height:844}});
      phase=name+'-unauthorized';assert.equal((await context.request.get(origin+'/api/state')).status(),401);
      phase=name+'-health';const health=await context.request.get(origin+'/api/health',{headers:{Authorization:'Bearer '+token}});
      assert.equal(health.status(),200);const result=await health.json();
      phase=name+'-revision';assert.equal(result.revision,revision);assert.equal(result.deployed,true);assert.equal(result.gateway_status,'available');
      phase=name+'-login';const page=await context.newPage();await page.goto(origin);
      await page.locator('#token').fill(token);await page.locator('#loginForm button').click();await page.locator('#workspace').waitFor({state:'visible'});
      phase=name+'-layout';layout=await page.evaluate(()=>({viewport:innerWidth,document:document.documentElement.scrollWidth}));
      assert(layout.document<=layout.viewport+1);
      phase=name+'-customer';const customer=await context.newPage();await customer.goto(origin+'/customer');
      await customer.locator('#loginForm').waitFor({state:'visible'});assert.equal((await customer.request.get(origin+'/api/customer/state')).status(),401);
      phase=name+'-qr';assert.equal((await context.request.get(origin+'/qr.js')).status(),200);
      await context.close();process.stdout.write('PORTAL-HTTPS '+name+' passed\n');
    }finally{await browser.close();}
  }
})().catch(error=>{
  const diagnostic={kind:error.name,code:typeof error.code==='string'&&/^[A-Z0-9_]{1,60}$/.test(error.code)?error.code:null,
    actual:['number','boolean'].includes(typeof error.actual)?error.actual:null,expected:['number','boolean'].includes(typeof error.expected)?error.expected:null,
    lastHttpStatus,lastNetworkCode,layout};
  process.stderr.write('VPN_PORTAL_CHECK_FAILED '+phase+' '+JSON.stringify(diagnostic)+'\n');process.exitCode=1;
});
