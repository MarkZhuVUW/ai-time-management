const {defineConfig}=require('@playwright/test');
module.exports=defineConfig({
  testDir:'./tests/acceptance',testMatch:'**/*.spec.cjs',
  timeout:45000,expect:{timeout:10000},workers:2,retries:0,
  outputDir:'test-results/artifacts',
  reporter:[['line'],['json',{outputFile:'test-results/acceptance.json'}],['html',{outputFolder:'test-results/report',open:'never'}]],
  use:{viewport:{width:390,height:844},isMobile:true,hasTouch:true,
    trace:'retain-on-failure',screenshot:'only-on-failure'},
  projects:[{name:'mobile-chromium',use:{browserName:'chromium'}},
    {name:'mobile-webkit',use:{browserName:'webkit'}}]
});
