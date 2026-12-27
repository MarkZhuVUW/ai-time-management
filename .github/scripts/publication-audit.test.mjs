import test from "node:test";
import assert from "node:assert/strict";
import {inspectFile,inspectDirectory,inspectHistory,historicalFixtureFinding} from "./publication-audit.mjs";

test("private exports and runtime state are rejected",()=>{
  for(const name of ["history-data/source-chat.zip.part000","private/source.json","data/evidence.json","reports/summary.json","tools/app/PROGRESS.md",".env.production","runtime.sqlite3.gz","screenshot.png","capture.har"])
    assert.ok(inspectFile(name,"").some(x=>x.category==="private-file"),name);
});
test("credential, contact and deployment values are reported without disclosure",()=>{
  const token="gh"+"p_"+"a".repeat(36);
  const mail="person"+"@"+"private-domain"+"."+"com";
  const origin="https://"+"vpn-"+"192-0-2-5"+".sslip.io";
  for(const value of [token,mail,origin,"U"+"9".repeat(7),"-----BEGIN "+"PRIVATE KEY-----"]) {
    const result=inspectFile("example.txt",value);
    assert.ok(result.length);
    assert.ok(!JSON.stringify(result).includes(value));
  }
});
test("all broker identity variants are flagged without disclosing the ID",()=>{
  for(const prefix of ["U","DU","DUR"]){
    const value=prefix+"9".repeat(7);
    const result=inspectFile("example.txt",value);
    assert.ok(result.some(x=>x.category==="broker-account-identity"));
    assert.ok(!JSON.stringify(result).includes(value));
  }
});
test("synthetic fixtures, public keys and no-reply authors are allowed",()=>{
  assert.deepEqual(inspectFile("examples/demo.json",'{"email":"owner@example.com"}'),[]);
  assert.deepEqual(inspectFile("source.py","owner@example.test owner@fixture.example 29388401+maintainer@users.noreply.github.com"),[]);
  assert.deepEqual(inspectFile("public.pem","-----BEGIN PUBLIC KEY-----"),[]);
});

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {execFileSync} from "node:child_process";
test("historical private data is rejected even after a file is removed",()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),"publication-history-"));
  const git=(...args)=>execFileSync("git",args,{cwd:root,stdio:"ignore"});
  try{
    git("init","-q");git("config","user.name","Test");git("config","user.email","test@example.com");
    fs.mkdirSync(path.join(root,"private"));
    fs.writeFileSync(path.join(root,"private","export.txt"),"U"+"9".repeat(7));
    git("add",".");git("commit","-qm","First");git("rm","-rq","private");
    fs.writeFileSync(path.join(root,"README.md"),"Synthetic project");
    git("add",".");git("commit","-qm","Second");
    const result=inspectHistory(root);
    assert.equal(result.revisions,2);
    assert.ok(result.findings.some(x=>x.category==="private-file"));
    assert.ok(result.findings.some(x=>x.category==="broker-account-identity"));
    assert.ok(!JSON.stringify(result).includes("U"+"9".repeat(7)));
  }finally{fs.rmSync(root,{recursive:true,force:true})}
});

test("directory audit covers clean, oversized, symlinked and private tracked files",()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),"publication-directory-"));
  const git=(...args)=>execFileSync("git",args,{cwd:root,stdio:"ignore"});
  try{
    git("init","-q");git("config","user.name","Test");git("config","user.email","test@example.com");
    fs.writeFileSync(path.join(root,"README.md"),"Synthetic project");
    fs.writeFileSync(path.join(root,"big.txt"),"x".repeat(1024*1024+1));
    fs.mkdirSync(path.join(root,"private"));
    fs.writeFileSync(path.join(root,"private","export.txt"),"synthetic");
    fs.symlinkSync("README.md",path.join(root,"link.md"));
    git("add",".");
    const result=inspectDirectory(root);
    assert.equal(result.files,4);
    assert.ok(result.findings.some(x=>x.path==="big.txt"&&x.category==="oversized-source"));
    assert.ok(result.findings.some(x=>x.path==="private/export.txt"&&x.category==="private-file"));
    assert.ok(result.findings.some(x=>x.path==="link.md"&&x.category==="non-regular-file"));
    assert.ok(!result.findings.some(x=>x.path==="README.md"));
  }finally{fs.rmSync(root,{recursive:true,force:true})}
});


test("historical synthetic account exception permits only exact immutable lines",()=>{
  const name="tools/ibkr-trader/tests/test_trade_history.py", sha="8c66cb77a651612817759c4949c55d36d198afe2";
  const finding={path:name,line:6,category:"broker-account-identity"};
  assert.equal(historicalFixtureFinding(name,sha,finding),true);
  assert.equal(historicalFixtureFinding(name,"a".repeat(40),finding),false);
  assert.equal(historicalFixtureFinding("other.py",sha,finding),false);
  assert.equal(historicalFixtureFinding(name,sha,{...finding,line:7}),false);
  assert.equal(historicalFixtureFinding(name,sha,{...finding,category:"credential"}),false);
  assert.ok(inspectFile(name,"DU"+"1".repeat(7)).length);
  assert.equal(historicalFixtureFinding("tools/ibkr-trader/tests/test_trade_history_scope.py",
      "31c561367fdfcb83be0a947ca06bada7ca2516e0",{...finding,line:11}),true);
});

test("reviewed historical mock webhook is allowed only at its exact immutable blob and line",()=>{
  const name="tools/wealth-calculator/akahu-service/test_budget_alert.py";
  const sha="65f0274ef5a37334f14abba3e6319a6076dbcb3c";
  const finding={path:name,line:57,category:"webhook"};
  assert.equal(historicalFixtureFinding(name,sha,finding),true);
  assert.equal(historicalFixtureFinding(name,"a".repeat(40),finding),false);
  assert.equal(historicalFixtureFinding("other.py",sha,finding),false);
  assert.equal(historicalFixtureFinding(name,sha,{...finding,line:58}),false);
  assert.equal(historicalFixtureFinding(name,sha,{...finding,category:"credential"}),false);
  // The current-snapshot scan continues to flag any literal webhook URL.
  const literal="https://discord.com"+"/api/webhooks/"+String(123)+"/"+"a".repeat(24);
  assert.ok(inspectFile(name,literal).some(x=>x.category==="webhook"));
});
