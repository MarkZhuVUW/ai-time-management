"""Use only the existing private, pinned operator route for owner-approved maintenance."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools/ibkr-trader/deploy'))
SUCCESS={'inspect_verified','already_configured','configured_without_restart'}
FAILURE={'unsupported_systemd','unexpected_unit','unexpected_dropin','verification_failed','backup_failed','reload_failed','effective_policy_mismatch','rollback_failed','preflight_error'}

DETAILS={'base_missing','base_unsafe','resident_missing','resident_unsafe','override_missing','override_unsafe','directory_missing','directory_unsafe','required_path_mismatch','unrecognized_dropin_path','dropin_set_changed','override_content_mismatch'}

def valid(value):
    stage=value.get('stage')
    if stage in FAILURE and (set(value)=={'stage'} or (set(value)=={'stage','detail'} and value['detail'] in DETAILS)):return value
    if stage not in SUCCESS or set(value)!={'stage','systemd_major','unit_policy_verified','no_restart'} or type(value['systemd_major']) is not int or not 250<=value['systemd_major']<=10000 or value['unit_policy_verified'] is not True or value['no_restart'] is not True:raise ValueError()
    return value

def main():
    from ssh_transport import private_target,proxy_options
    mode=os.environ['HANDOFF_MODE']
    if os.environ.get('GITHUB_REF')!='refs/heads/master' or os.environ.get('GITHUB_EVENT_NAME')!='workflow_dispatch' or mode not in ('inspect','apply'):
        raise ValueError()
    if mode=='apply' and os.environ.get('HANDOFF_APPROVED')!='true':raise ValueError()
    target,jump=private_target(os.environ['RAD_DEPLOY_HOST'],os.environ['RAD_DEPLOY_JUMP_HOST'])
    if not jump:raise ValueError()
    payload=Path(__file__).with_name('rad-gateway-handoff-maintenance.py').read_text()+'\nprint(json.dumps(remote_result('+repr(mode)+'),separators=(",",":")))\n'
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder);key=root/'operator';known=root/'known_hosts'
        key.touch(mode=0o600);key.write_text(os.environ['RAD_OCI_ADMIN_SSH_KEY'].rstrip()+'\n')
        known.touch(mode=0o600);known.write_text(os.environ['RAD_DEPLOY_KNOWN_HOSTS'])
        options=proxy_options(root,target,jump,key,known,os.environ['RAD_DEPLOY_SSH_KEY'])
        base=['-i',str(key),'-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(known),'-o','ConnectTimeout=15']
        result=subprocess.run(['ssh',*options,*base,'ubuntu@'+target,'sudo -n python3 -'],input=payload.encode(),capture_output=True,timeout=240)
        if result.returncode or len(result.stdout)>1000:raise ValueError()
        value=valid(json.loads(result.stdout))
        print('RAD_HANDOFF_MAINTENANCE '+json.dumps(value,separators=(',',':')),flush=True)
        if value['stage'] not in SUCCESS:raise SystemExit(1)
        if mode=='apply' and value['stage']=='inspect_verified':raise SystemExit(1)

if __name__=='__main__':
    try:main()
    except Exception:
        # Do not emit raw host/SSH output or local paths on failure.
        print('RAD_HANDOFF_MAINTENANCE transport_or_validation_unavailable',file=sys.stderr)
        raise SystemExit(1) from None
