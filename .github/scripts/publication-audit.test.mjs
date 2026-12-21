import test from "node:test";
import assert from "node:assert/strict";
import {inspectFile,inspectDirectory,inspectHistory} from "./publication-audit.mjs";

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
