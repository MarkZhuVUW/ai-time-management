"""Build a deterministic, allowlisted local control-plane release. Never deploy."""
import argparse
import hashlib
import json
import io
import re
import zipfile
import stat
import shutil
from pathlib import Path

FILES=(
 "control/__init__.py","control/store.py","control/server.py","control/security.py",
 "control/billing.py","control/metering.py","control/gateway.py","control/transports.py",
 "control/reliability.py","control/backup.py","control/release.py","control/accounts.py","control/operations.py","control/privacy.py","control/live_gateway.py","control/products/__init__.py","control/products/global_vpn.py","control/products/china_accelerator.py",
 "deploy/peer_agent.py",
 "control/site/index.html","control/site/style.css","control/site/app.js",
 "control/site/customer.html","control/site/customer.js","control/site/onboard.js",
 "README.md","ROADMAP.md","docs/OPERATIONS.md","docs/RELIABILITY.md","docs/PRIVACY.md","package.json"
)

def build(root,destination,revision):
    if not re.fullmatch(r"[0-9a-f]{40}",revision): raise ValueError("Exact source commit required")
    root=Path(root).resolve()
    dest=Path(destination)
    manifest={"revision":revision,"mode":"local_only","files":{}}
    entries={}
    for name in sorted(FILES):
        src=root/name
        if not src.is_file() or src.is_symlink() or not src.resolve().is_relative_to(root): raise ValueError("Missing or unsafe release entry: "+name)
        raw=src.read_bytes()
        entries[name]=raw
        manifest["files"][name]=hashlib.sha256(raw).hexdigest()
    entries["MANIFEST.json"]=(json.dumps(manifest,sort_keys=True,indent=2)+"\n").encode()
    # Exclusive creation: do not overwrite an existing release.
    with dest.open("xb") as f:
        with zipfile.ZipFile(f,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:
            for name,data in sorted(entries.items()):
                info=zipfile.ZipInfo(name,(2020,1,1,0,0,0))
                info.compress_type=zipfile.ZIP_DEFLATED
                info.external_attr=0o100644<<16
                z.writestr(info,data)
    return {"archive":dest.name,"sha256":hashlib.sha256(dest.read_bytes()).hexdigest(),"revision":revision,"deployed":False}

def verify(archive,expected):
    if not isinstance(expected,str) or not re.fullmatch(r"[0-9a-f]{64}",expected):raise ValueError("Trusted SHA-256 required")
    p=Path(archive)
    if p.is_symlink() or not p.is_file() or p.stat().st_size>20*1024*1024:raise ValueError("Invalid archive")
    raw=p.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=expected:raise ValueError("Release checksum mismatch")
    try:
        return verify_zip(raw)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, UnicodeError, TypeError, KeyError) as exc:
        raise ValueError("Invalid release archive") from exc

def verify_zip(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        items=z.infolist()
        if len(items)!=len(FILES)+1 or {i.filename for i in items}!=set(FILES)|{"MANIFEST.json"}:raise ValueError("Unexpected archive entries")
        if any(i.file_size>2*1024*1024 or i.is_dir() or stat.S_IFMT(i.external_attr>>16) not in (0,stat.S_IFREG) for i in items):raise ValueError("Unsafe archive entries")
        manifest=json.loads(z.read("MANIFEST.json"))
        if not isinstance(manifest,dict) or set(manifest)!={"mode","revision","files"} or manifest.get("mode")!="local_only":
            raise ValueError("Invalid manifest")
        revision=manifest["revision"]; hashes=manifest["files"]
        if not isinstance(revision,str) or not re.fullmatch(r"[0-9a-f]{40}",revision) or not isinstance(hashes,dict) or set(hashes)!=set(FILES):
            raise ValueError("Invalid manifest")
        if any(not isinstance(h,str) or not re.fullmatch(r"[0-9a-f]{64}",h) for h in hashes.values()):
            raise ValueError("Invalid file digest")
        payload={}
        for name in FILES:
            value=z.read(name)
            if hashlib.sha256(value).hexdigest()!=manifest["files"][name]:raise ValueError("File checksum mismatch: "+name)
            payload[name]=value
        payload["MANIFEST.json"]=z.read("MANIFEST.json")
        return manifest,payload

def stage(archive,expected,destination):
    manifest,files=verify(archive,expected)
    dest=Path(destination)
    if dest.exists() or dest.is_symlink() or not dest.parent.is_dir():raise ValueError("Stage destination must be a new directory")
    # mkdir is exclusive; never overwrite a pre-existing installation.
    dest.mkdir(mode=0o700)
    try:
        for name,value in files.items():
            p=dest/name;p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            with p.open("xb") as f:f.write(value)
        return {"revision":manifest["revision"],"files":len(files),"staged":True,"deployed":False}
    except BaseException:
        shutil.rmtree(dest)
        raise

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--revision");p.add_argument("--output");p.add_argument("--verify");p.add_argument("--sha256");p.add_argument("--stage");a=p.parse_args()
    if a.verify:
        if a.revision or a.output or not a.sha256:p.error("Verification requires --verify and --sha256; optional --stage")
        result=stage(a.verify,a.sha256,a.stage) if a.stage else {"revision":verify(a.verify,a.sha256)[0]["revision"],"verified":True,"deployed":False}
    else:
        if not a.revision or not a.output or a.sha256 or a.stage:p.error("Build requires --revision and --output")
        result=build(Path(__file__).resolve().parents[1],a.output,a.revision)
    print(json.dumps(result,indent=2))
if __name__=="__main__":main()
