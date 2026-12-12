// Run inside a client namespace containing only loopback and the actual WireGuard interface.
const {chromium}=require('playwright');
(async()=>{
  const mode=process.argv[2],expected=process.env.VPN_LIVE_PUBLIC_IP;
  const browser=await chromium.launch({headless:true,args:['--disable-features=DnsOverHttps']});
  let connected=false;
  try{
    const context=await browser.newContext({proxy:undefined}),page=await context.newPage();
    try{
      await page.goto('https://www.cloudflare.com/cdn-cgi/trace?probe='+Date.now(),{timeout:8000,waitUntil:'domcontentloaded'});
      const text=await page.locator('body').textContent();
      connected=new RegExp('^ip='+expected.replaceAll('.','\\.')+'$','m').test(text);
    }catch{}
    if(connected!==(mode==='connected'))throw Error('Unexpected outside tunnel result');
    process.stdout.write(JSON.stringify({connected,verified_egress:connected?expected:null})+'\n');
    await context.close();
  }finally{await browser.close();}
})().catch(()=>{process.stderr.write('Actual connected-browser egress expectation failed\n');process.exitCode=1;});
