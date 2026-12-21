"""One-time scoped read-only TWR field/units verification.
Only aggregate flags/counts/date coverage are emitted; no account IDs, tokens,
balances, returns, session cookies, or source report content."""
import os,sys,subprocess,shlex,tempfile,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"tools/ibkr-trader/deploy"))
from ssh_transport import private_target,proxy_options
REMOTE=r'''
import os,stat,json,re,gzip,hashlib,xml.etree.ElementTree as ET
from pathlib import Path
from decimal import Decimal
R=Path("/var/lib/rad-trader")
def regular(p):
    s=p.lstat()
    return stat.S_ISREG(s.st_mode) and not p.is_symlink() and not s.st_mode&0o077
def run():
    out={}
    try:
        meta=R/"resident-session.json"
        if not regular(meta):return {"stage":"resident_identity_unavailable"}
        acc=json.loads(meta.read_text()).get("account")
        if not isinstance(acc,str) or not re.fullmatch(r"(U|DU|DUR)[0-9]+",acc):return {"stage":"resident_identity_unavailable"}
        out["mode"]="PAPER" if acc.startswith("D") else "LIVE"
        if out["mode"]!="LIVE":return {**out,"stage":"not_live_account"}
        h=hashlib.sha256(acc.encode()).hexdigest()
        p=R/"history"/(h+".json");d=R/"history"/"reports"/h
        config=R/"flex-accounts"/(h+".json")
        if regular(config):
            c=json.loads(config.read_text())
            if c.get("account")!=acc:return {**out,"stage":"scope_mismatch"}
            out["archive_replay_schema"]=c.get("archive_replay_schema",0)
        if regular(p):
            history=json.loads(p.read_text())
            intervals=history.get("twr_intervals",[])
            out["stored_official_intervals"]=len(intervals)
            if intervals:out["last_official_end"]=max(x["date"] for x in intervals)
            date=history.get("confirmed_through")
            if isinstance(date,str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",date):out["confirmed_through"]=date
        if d.is_symlink() or d.stat().st_mode&0o077:return {**out,"stage":"private_archive_unavailable"}
        out.update({"sample_reports":0,"sample_statements":0,"statements_with_twr":0,"daily_no_flow_percent_matches":0,"daily_no_flow_fraction_matches":0})
        for path in sorted(d.glob("*.xml.gz"),key=lambda p:p.stat().st_mtime,reverse=True)[:30]:
            if not regular(path):continue
            try:
                with gzip.open(path,"rb") as f:raw=f.read(4000001)
                if len(raw)>4000000 or hashlib.sha256(raw).hexdigest()!=path.name[:64]:continue
                root=ET.fromstring(raw)
                out["sample_reports"]+=1
                for st in root.findall("./FlexStatements/FlexStatement"):
                    info=st.find("AccountInformation")
                    ch=st.find("ChangeInNAV")
                    if st.get("accountId")!=acc or info is None or info.get("currency")!="NZD" or ch is None or ch.get("accountId")!=acc:continue
                    out["sample_statements"]+=1
                    raw_twr=ch.get("twr")
                    if raw_twr is None or not raw_twr.strip():continue
                    try:
                        val=Decimal(raw_twr.strip().removesuffix("%"))
                        if not val.is_finite():continue
                        out["statements_with_twr"]+=1
                        if ch.get("fromDate")!=ch.get("toDate"):continue
                        start=Decimal(ch.get("startingValue","0"));end=Decimal(ch.get("endingValue","0"))
                        if start<=0 or not end.is_finite() or Decimal(ch.get("depositsWithdrawals","0"))!=0:continue
                        calc=(end/start-1)*100
                        if abs(calc)<Decimal("0.15"):continue
                        if abs(val-calc)<Decimal("0.025"):out["daily_no_flow_percent_matches"]+=1
                        if abs(100*val-calc)<Decimal("0.025"):out["daily_no_flow_fraction_matches"]+=1
                    except Exception:continue
            except Exception:continue
        out["stage"]="verified_archive_metadata"
    except Exception as e:
        out["stage"]="metadata_unavailable"
        out["error_type"]=type(e).__name__
    return out
print("RAD_TWR_METADATA="+json.dumps(run(),separators=(",",":")),flush=True)
'''
def main():
    host,jump=private_target(os.environ["RAD_DEPLOY_HOST"],os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    with tempfile.TemporaryDirectory(prefix="rad-twr-readonly-") as folder:
        root=Path(folder);key=root/"operator";known=root/"known_hosts"
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n");key.chmod(0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        opts=proxy_options(root,host,jump,key,known,os.environ.get("RAD_DEPLOY_SSH_KEY"))
        args=["ssh",*opts,"-T","-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=15","ubuntu@"+host,"sudo -n /opt/rad-ibgateway/venv/bin/python -I -B -c "+shlex.quote(REMOTE)]
        p=subprocess.run(args,capture_output=True,check=True,timeout=60)
        result=[line for line in p.stdout.decode().splitlines() if line.startswith("RAD_TWR_METADATA=")]
        if len(result)!=1:raise RuntimeError("No redacted metadata")
        print(result[0],flush=True)
if __name__=="__main__":main()
