const {chromium}=require('playwright');
async function main(){
  const [nonce,address,mode]=process.argv.slice(2),browser=await chromium.launch({headless:true});
  let connected=false;
  try{const page=await browser.newPage();try{await page.goto('http://10.66.0.1:9000/?nonce='+Date.now(),{timeout:4000,waitUntil:'domcontentloaded'});connected=(await page.locator('h1').textContent())===nonce&&(await page.locator('#peer').textContent())===address;}catch{}
    if(mode!=='traffic'&&connected!==(mode==='connected'))throw Error('Connected-browser path did not match expected '+mode);
    console.log(JSON.stringify({connected,expected:mode,source_address:connected?address:null}));
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
