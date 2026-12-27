import fs from "node:fs";
import path from "node:path";
import {execFileSync} from "node:child_process";
import {fileURLToPath} from "node:url";

const forbiddenPaths = /(?:^|\/)(?:private|history-data|data|reports|original-documents|node_modules|playwright-report|test-results)(?:\/|$)|(?:^|\/)(?:PROGRESS[^/]*\.md|\.env(?:\..*)?|\.envrc|id_(?:rsa|ed25519))(?:$)|\.(?:sqlite3?|db|gz|zip|zip\.part\d*|xlsx|pdf|png|har|pcap|p12|pfx|key|bak|backup)$/i;
const email = /\b[A-Z0-9._%+-]+@([A-Z0-9.-]+\.[A-Z]{2,})\b/ig;
const rules = [
  ["private-key", /-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----/g],
  ["credential", /\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16}|sk-[A-Za-z0-9_-]{30,}|xox[baprs]-[A-Za-z0-9-]{20,})\b/g],
  ["webhook", /https?:\/\/(?:canary\.|ptb\.)?discord(?:app)?\.com\/api\/webhooks\/[^\s"'<>]+/g],
  ["broker-account-identity", /\b(?:DUR|DU|U)[0-9]{6,12}\b/g],
  ["cloud-identity", /\bocid1\.[a-z]+\.[a-z0-9.-]*[a-z0-9]{32,}/g],
  ["captcha-site-identity", /\b0x4AAAA[A-Za-z0-9_-]{12,}/g],
  ["deployment-domain", /https?:\/\/[^\s"'<>]*(?:\d+-\d+-\d+-\d+|trycloudflare\.com)[^\s"'<>]*/g],
];
export function inspectFile(name, content) {
  const findings=[];
  if(forbiddenPaths.test(name))findings.push({path:name,line:1,category:"private-file"});
  if(content.includes("\u0000"))findings.push({path:name,line:1,category:"binary-file"});
  for(const [category,expression] of rules) {
    for(const match of content.matchAll(expression)) {
      if(category==="deployment-domain" && /(?:\/tests\/)/.test(name) && /(?:8-8-8-8|1-1-1-1|192-0-2-\d+|198-51-100-\d+|203-0-113-\d+)\.(?:sslip|nip)\.io/.test(match[0]))continue;
      findings.push({path:name,line:content.slice(0,match.index).split("\n").length,category});
    }
  }
  for(const match of content.matchAll(email)) {
    const domain=match[1].toLowerCase();
    if(!/(?:^|\.)(?:example\.(?:com|org|net)|example|test|invalid|localhost)$/.test(domain) && domain!=="users.noreply.github.com" && !domain.endsWith(".service"))
      findings.push({path:name,line:content.slice(0,match.index).split("\n").length,category:"contact-address"});
  }
  return findings;
}
export function inspectDirectory(root) {
  const names=execFileSync("git",["ls-files","-z"],{cwd:root,encoding:"utf8"}).split("\0").filter(Boolean);
  const findings=[];
  for(const name of names) {
    const target=path.join(root,name), stat=fs.lstatSync(target);
    if(!stat.isFile())findings.push({path:name,line:1,category:"non-regular-file"});
    else if(stat.size>1024*1024)findings.push({path:name,line:1,category:"oversized-source"});
    else findings.push(...inspectFile(name,fs.readFileSync(target,"utf8")));
  }
  return {files:names.length,findings};
}
// Reviewed immutable historical test blobs accidentally used synthetic
// account fixtures or the literal prefix of a mock webhook. Keep
// current snapshots and every other finding under the full privacy rules;
// no mutable path, wildcard account identifier, or real-data exemption.
export function historicalFixtureFinding(name,sha,finding) {
  if(finding.category==="webhook") {
    // This exact prior test blob contained only the constant URL prefix,
    // fictional three-digit ID and generated repeated character token;
    // a mock opener intercepted the request. No real credential existed.
    return name==="tools/wealth-calculator/akahu-service/test_budget_alert.py"
      && sha==="65f0274ef5a37334f14abba3e6319a6076dbcb3c" && finding.line===57;
  }
  if(finding.category!=="broker-account-identity")return false;
  return (name==="tools/ibkr-trader/tests/test_trade_history.py"
      && sha==="8c66cb77a651612817759c4949c55d36d198afe2"
      && [6,53,60].includes(finding.line))
    || (name==="tools/ibkr-trader/tests/test_trade_history_scope.py"
      && sha==="31c561367fdfcb83be0a947ca06bada7ca2516e0"
      && finding.line===11);
}
// Each unique path/blob pair is inspected once. Never check out historical code.
export function inspectHistory(root) {
  const git = (...args) => execFileSync("git",args,{cwd:root,encoding:"utf8",maxBuffer:16*1024*1024});
  const revisions = git("rev-list","--all").trim().split("\n").filter(Boolean);
  const seen = new Set();
  const findings = [];
  for(const revision of revisions) {
    for(const entry of git("ls-tree","-r","-z","-l",revision).split("\0").filter(Boolean)) {
      const tab = entry.indexOf("\t");
      const [mode,type,sha,size] = entry.slice(0,tab).split(/\s+/);
      const name = entry.slice(tab+1), key = JSON.stringify([sha,name]);
      if(seen.has(key))continue;
      seen.add(key);
      if(type!=="blob" || !["100644","100755"].includes(mode))findings.push({path:name,line:1,category:"non-regular-file"});
      else if(Number(size)>1024*1024)findings.push({path:name,line:1,category:"oversized-source"});
      else findings.push(...inspectFile(name,git("cat-file","blob",sha)).filter(finding=>!historicalFixtureFinding(name,sha,finding)));
    }
  }
  return {revisions:revisions.length,files:seen.size,findings};
}
if(process.argv[1] && path.resolve(process.argv[1])===fileURLToPath(import.meta.url)) {
  const result=process.argv.includes("--history")?inspectHistory(process.cwd()):inspectDirectory(process.cwd());
  console.log(JSON.stringify(result,null,2));
  if(result.findings.length)process.exitCode=1;
}
