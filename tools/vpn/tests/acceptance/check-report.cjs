const fs=require('node:fs');
const report=JSON.parse(fs.readFileSync('test-results/acceptance.json','utf8'));
const features=new Map();
function walk(suite){
  for(const spec of suite.specs||[]){
    const id=spec.title.split(' ')[0];if(!/^[A-Z]+-/.test(id))throw Error('Feature ID missing: '+spec.title);
    const row=features.get(id)||{title:spec.title,projects:{}};
    for(const test of spec.tests){
      if(!test.results.length||test.results.some(r=>r.status!=='passed'))throw Error('Functional acceptance failed/skipped: '+spec.title+' '+test.projectName);
      row.projects[test.projectName]='passed';
    }
    features.set(id,row);
  }
  for(const child of suite.suites||[])walk(child);
}
for(const suite of report.suites)walk(suite);
if(features.size!==27||!features.has('CUSTOMER-02'))throw Error('Expected 27 named feature tests including CUSTOMER-02; found '+features.size);
for(const row of features.values())for(const project of ['mobile-chromium','mobile-webkit'])if(row.projects[project]!=='passed')throw Error('Project result missing: '+row.title+' '+project);
const event=process.env.GITHUB_EVENT_PATH?JSON.parse(fs.readFileSync(process.env.GITHUB_EVENT_PATH,'utf8')):{};
const source=event.pull_request?.head?.sha||process.env.GITHUB_SHA||'local';
const rows=['# Synthetic functional acceptance','',`Source: ${source}`,'',
  'Every case uses a fresh real local application and synthetic SQLite data. Sandbox-02 explicitly simulates the provider; no real provider or OCI acceptance is implied.','',
  '| Test | Chromium mobile | WebKit mobile |','|---|---|---|',
  ...[...features.values()].map(row=>'| '+row.title+' | passed | passed |')];
fs.writeFileSync('test-results/ACCEPTANCE.md',rows.join('\n')+'\n');
if(process.env.GITHUB_STEP_SUMMARY)fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY,rows.join('\n')+'\n');
console.log('27 named features / 54 browser-project tests passed; source '+source);
