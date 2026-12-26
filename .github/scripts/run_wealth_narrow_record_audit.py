"""Request encrypted record reconciliation only on the existing private host."""
import base64, datetime as dt, ipaddress, os, subprocess, sys, tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools/ibkr-trader/deploy'))

def main():
    from ssh_transport import private_target,proxy_options
    if os.environ.get('GITHUB_REF')!='refs/heads/master' or os.environ.get('GITHUB_EVENT_NAME')!='workflow_dispatch' or os.environ.get('AUDIT_APPROVED')!='true':raise ValueError()
    start,end=os.environ['AUDIT_START'],os.environ['AUDIT_END']
    mode=os.environ['AUDIT_MODE']
    if mode=='inventory':
        if start or end:raise ValueError()
    else:
        a,b=dt.date.fromisoformat(start),dt.date.fromisoformat(end)
        if a.isoformat()!=start or b.isoformat()!=end or not 1<=(b-a).days<=4 or a.year!=b.year or a.month!=(b-dt.timedelta(days=1)).month:raise ValueError()
    cert=base64.b64decode(os.environ['AUDIT_CERT'],validate=True)
    if not 100<=len(cert)<=5000:raise ValueError()
    if mode not in ('source','application','stored','inventory'):raise ValueError()
    arm,edge=private_target(os.environ['RAD_DEPLOY_HOST'],os.environ['RAD_DEPLOY_JUMP_HOST'])
    if not edge:raise ValueError()
    source=Path(__file__).with_name('wealth-narrow-record-audit.py').read_text()
    if mode=='inventory':call='audit_inventory()'
    elif mode in ('source','stored'):call=('audit_source' if mode=='source' else 'audit_stored')+'('+repr(start)+','+repr(end)+')'
    else:
        public=ipaddress.IPv4Address(os.environ['RAD_OCI_PUBLIC_HOST'])
        if not public.is_global:raise ValueError()
        host='rad-trader.'+str(public).replace('.','-')+'.sslip.io'
        call='audit_application('+repr(host)+','+repr(start)+','+repr(end)+')'
    payload=source+'\nimport sys\nsys.stdout.buffer.write(encrypt('+call+','+repr(cert)+'))\n'
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder);key=root/'operator';known=root/'known_hosts'
        key.touch(mode=0o600);key.write_text(os.environ['RAD_OCI_ADMIN_SSH_KEY'].rstrip()+'\n')
        known.touch(mode=0o600);known.write_text(os.environ['RAD_DEPLOY_KNOWN_HOSTS'])
        base=['-i',str(key),'-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(known),'-o','ConnectTimeout=15']
        opts=proxy_options(root,arm,edge,key,known,os.environ['RAD_DEPLOY_SSH_KEY']) if mode=='application' else []
        result=subprocess.run(['ssh',*opts,*base,'ubuntu@'+(arm if mode=='application' else edge),'python3 -' if mode=='application' else 'sudo -n python3 -'],input=payload.encode(),capture_output=True,timeout=180)
        # The remote output is authenticated ciphertext, never plaintext rows.
        if result.returncode or not 100<=len(result.stdout)<=320_000:raise ValueError()
        out=Path(os.environ['RUNNER_TEMP'])/'wealth-narrow-record-audit.cms'
        fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'wb') as f:f.write(result.stdout)
        subprocess.run(['openssl','cms','-cmsout','-inform','DER','-in',str(out),'-noout'],capture_output=True,check=True,timeout=5)
        print('Private bounded comparison encrypted on source host.',flush=True)

if __name__=='__main__':
    try:main()
    except Exception:
        print('Private bounded comparison unavailable; no transaction detail emitted.',file=sys.stderr)
        raise SystemExit(1) from None
