const {test:base,expect}=require('@playwright/test');
const {spawn,execFileSync}=require('node:child_process');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {createServer}=require('node:net');
const {randomBytes}=require('node:crypto');
const ROOT=path.resolve(__dirname,'../..'),PYTHON=process.env.PYTHON||'python3';
const KEY=Buffer.from(Array.from({length:32},(_,i)=>i+1)).toString('base64');
const CLIENT=Buffer.from(Array.from({length:32},(_,i)=>i+2)).toString('base64');
const CLIENT2=Buffer.from(Array.from({length:32},(_,i)=>i+3)).toString('base64');
const NODE={name:'Sydney fixture',region:'AU',endpoint:'192.0.2.1:51820',public_key:KEY,capacity:20};
const delay=ms=>new Promise(r=>setTimeout(r,ms));
const test=base.extend({
  simulatedProvider:[false,{option:true}],
  vpn:async({simulatedProvider},use,testInfo)=>{
    const dir=fs.mkdtempSync(path.join(os.tmpdir(),'vpn-acceptance-')),db=path.join(dir,'db.sqlite3');
    const admin=randomBytes(32).toString('base64url'),webhookSecret='whsec_synthetic_acceptance_only';
    const port=await new Promise(resolve=>{const s=createServer();s.listen(0,'127.0.0.1',()=>{const p=s.address().port;s.close(()=>resolve(p));});});
    const origin='http://127.0.0.1:'+port;
    const env={...process.env,PYTHONUNBUFFERED:'1',VPN_ADMIN_TOKEN:admin,VPN_STRIPE_TEST_KEY:'',VPN_STRIPE_WEBHOOK_SECRET:'',
      VPN_TEST_SIMULATED_PROVIDER:simulatedProvider?'1':'0',VPN_TEST_WEBHOOK_SECRET:webhookSecret};
    let log='';
    function launch(database,cwd=ROOT,production=false){
      const args=production?['-m','control.server','--db',database,'--port',String(port)]:['tests/acceptance/server_fixture.py','--db',database,'--port',String(port)];
      const child=spawn(PYTHON,args,{cwd,env:{...env,PYTHONPATH:''},stdio:['ignore','pipe','pipe']});
      child.stdout.on('data',b=>log+=b);child.stderr.on('data',b=>log+=b);return child;
    }
    let proc=launch(db);
    async function stop(){
      if(proc.exitCode!==null||proc.signalCode!==null)return;
      const finished=new Promise(resolve=>{const timer=setTimeout(resolve,1500);proc.once('exit',()=>{clearTimeout(timer);resolve();});});
      proc.kill();await finished;
      if(proc.exitCode===null&&proc.signalCode===null){
        const killed=new Promise(resolve=>{const timer=setTimeout(resolve,2000);proc.once('exit',()=>{clearTimeout(timer);resolve();});});
        proc.kill('SIGKILL');await killed;
        if(proc.exitCode===null&&proc.signalCode===null)throw Error('Fixture server failed to terminate');
      }
    }
    async function ready(){
      let ready=false;
      const deadline=Date.now()+20000;
      while(Date.now()<deadline){
        if(proc.exitCode!==null||proc.signalCode!==null)throw Error('Fixture server failed: '+log);
        try{const response=await fetch(origin+'/api/health',{headers:{Authorization:'Bearer '+admin,Connection:'close'},signal:AbortSignal.timeout(700)});
          if(response.ok&&(await response.json()).scope==='local_control_plane'){ready=true;break;}}
        catch{}await delay(100);
      }
      if(!ready)throw Error('Fixture server readiness timeout: '+log);
    }
    try{
      await ready();
      async function request(route,data,token=admin,status=200){
        const response=await fetch(origin+route,{method:data===undefined?'GET':'POST',
          headers:{Authorization:'Bearer '+token,Origin:origin,...(data===undefined?{}:{'Content-Type':'application/json'})},
          ...(data===undefined?{}:{body:JSON.stringify(data)})});
        const body=await response.json();expect(response.status,route+' '+JSON.stringify(body)).toBe(status);return body;
      }
      const post=(route,data,token=admin,status=200)=>request(route,data,token,status);
      const get=(route,token=admin,status=200)=>request(route,undefined,token,status);
      function sql(statement,args=[]){execFileSync(PYTHON,['-c','import sqlite3,sys,json; c=sqlite3.connect(sys.argv[1]); c.execute(sys.argv[2],json.loads(sys.argv[3])); c.commit(); c.close()',db,statement,JSON.stringify(args)],{cwd:ROOT,env,stdio:'pipe'});}
      async function seed(options={}){
        const email=options.email||'customer@fixture.example';
        const uid=(await post('/api/users',{email})).id;
        const plan={name:'MVP fixture',price_cents:500,currency:'NZD',days:30,quota_gb:1,device_limit:options.device_limit||2};
        const pid=(await post('/api/plans',plan)).id;
        if(options.pay!==false)await post('/api/receipt',{reference:'fixture-receipt',user_id:uid,plan_id:pid,amount_cents:500,currency:'NZD'});
        const nid=options.node===false?null:(await post('/api/nodes',NODE)).id;
        const token=(await post('/api/customer-token',{id:uid})).token;
        return {uid,pid,nid,token,email,plan};
      }
      async function submit(page,form,route,status=200){
        const responsePromise=page.waitForResponse(r=>r.url()===origin+route&&r.request().method()==='POST');
        await page.locator(form).locator('button:not([type]),button[type=submit]').click();
        const response=await responsePromise;expect(response.status(),route).toBe(status);
        await expect(page.locator('#message')).not.toHaveAttribute('aria-busy','true');
        return response.json();
      }
      const adminLogin=async page=>{await page.goto(origin);await page.locator('#token').fill(admin);await page.locator('#loginForm button').click();await expect(page.locator('#workspace')).toBeVisible();};
      const customerLogin=async(page,token)=>{await page.goto(origin+'/customer');await page.locator('#token').fill(token);await page.locator('#loginForm button').click();await expect(page.locator('#workspace')).toBeVisible();};
      async function enroll(page,name='Fixture phone'){
        await page.locator('#deviceForm input[name=name]').fill(name);await page.locator('#generateKey').click();
        await expect(page.locator('#deviceForm input[name=public_key]')).toHaveValue(/^[A-Za-z0-9+/]{43}=$/);
        const result=await submit(page,'#deviceForm','/api/customer/device');
        await expect(page.locator('#devices .entry').filter({hasText:name})).toBeVisible();return result.id;
      }
      const cli=(module,args)=>JSON.parse(execFileSync(PYTHON,['-m',module,...args],{cwd:ROOT,env,encoding:'utf8'}));
      const restart=async(database=db,cwd=ROOT,production=false)=>{await stop();proc=launch(database,cwd,production);await ready();};
      await use({dir,db,admin,origin,webhookSecret,post,get,sql,seed,submit,adminLogin,customerLogin,enroll,cli,restart,env});
    }finally{
      await stop();
      if(testInfo.status!==testInfo.expectedStatus)await testInfo.attach('synthetic-server.log',{body:Buffer.from(log),contentType:'text/plain'});
      fs.rmSync(dir,{recursive:true,force:true});
    }
  }
});
module.exports={test,expect,KEY,CLIENT,CLIENT2,NODE,PYTHON,ROOT};
