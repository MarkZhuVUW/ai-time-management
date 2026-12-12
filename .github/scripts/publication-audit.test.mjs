import test from "node:test";
import assert from "node:assert/strict";
import {inspectFile} from "./publication-audit.mjs";

test("private exports and runtime state are rejected",()=>{
  for(const name of ["history-data/source-chat.zip.part000","private/source.json","data/evidence.json","reports/summary.json","tools/app/PROGRESS.md",".env.production","runtime.sqlite3.gz","screenshot.png","capture.har"])
    assert.ok(inspectFile(name,"").some(x=>x.category==="private-file"),name);
});
test("credential, contact and deployment values are reported without disclosure",()=>{
  const token="gh"+"p_"+"a".repeat(36);
  const mail="person"+"@"+"private-domain"+"."+"com";
  const origin="https://"+"vpn-"+"192-0-2-5"+".sslip.io";
  for(const value of [token,mail,origin,"-----BEGIN "+"PRIVATE KEY-----"]) {
    const result=inspectFile("example.txt",value);
    assert.ok(result.length);
    assert.ok(!JSON.stringify(result).includes(value));
  }
});
test("synthetic fixtures, public keys and no-reply authors are allowed",()=>{
  assert.deepEqual(inspectFile("examples/demo.json",'{"email":"owner@example.com"}'),[]);
  assert.deepEqual(inspectFile("source.py","owner@example.test owner@fixture.example 29388401+maintainer@users.noreply.github.com"),[]);
  assert.deepEqual(inspectFile("public.pem","-----BEGIN PUBLIC KEY-----"),[]);
});
