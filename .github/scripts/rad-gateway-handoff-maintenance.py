"""One approved, narrow systemd maintenance operation; no broker/API calls."""
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

UNIT = 'rad-gateway-app.service'
BASE = Path('/etc/systemd/system') / UNIT
DIR = BASE.with_name(BASE.name + '.d')
RESIDENT = DIR / 'resident.conf'
OVERRIDE = DIR / 'zz-native-handoff.conf'
BACKUP = Path('/var/backups/rad-gateway-handoff')
ORIGINAL_RESIDENT = b'[Service]\nRestart=always\nRestartSec=15\n'
DESIRED = b'[Service]\n# Allow the broker native successor to retain the resident unit.\nExitType=cgroup\n'
PROPS = ('LoadState','ActiveState','SubState','Type','ExitType','KillMode','Restart','RestartUSec',
         'MainPID','NRestarts','FragmentPath','DropInPaths','NeedDaemonReload')
STAGES = frozenset({'inspect_verified','already_configured','configured_without_restart','unsupported_systemd',
    'unexpected_unit','unexpected_dropin','verification_failed','backup_failed','reload_failed',
    'effective_policy_mismatch','rollback_failed','preflight_error'})

class MaintenanceError(Exception):
    def __init__(self, code, detail=None):
        if code not in STAGES: code='preflight_error'
        self.code=code
        self.detail=detail
        super().__init__(code)

def command(*args):
    # Never print stdout/stderr from the host; unit output may have local paths.
    result=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=40)
    if result.returncode:raise MaintenanceError('verification_failed')
    return result.stdout

def systemd_major():
    first=command('/usr/bin/systemctl','--version').splitlines()[0]
    m=re.match(r'^systemd\s+(\d+)\b',first)
    if not m or int(m[1])<250:raise MaintenanceError('unsupported_systemd')
    return int(m[1])

def state():
    raw=command('/usr/bin/systemctl','show',*('--property='+p for p in PROPS),UNIT)
    values=dict(line.split('=',1) for line in raw.splitlines() if '=' in line)
    if set(values)!=set(PROPS):raise MaintenanceError('unexpected_unit')
    return values

def root_file(path):
    tag='base' if path==BASE else 'resident' if path==RESIDENT else 'override'
    try:s=path.lstat()
    except OSError:raise MaintenanceError('unexpected_dropin',tag+'_missing') from None
    if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_mode&0o022 or s.st_size>65536:
        raise MaintenanceError('unexpected_dropin',tag+'_unsafe')
    return path.read_bytes()

def root_dir(path):
    try:s=path.lstat()
    except OSError:raise MaintenanceError('unexpected_dropin','directory_missing') from None
    if not stat.S_ISDIR(s.st_mode) or s.st_uid!=0 or s.st_mode&0o022:
        raise MaintenanceError('unexpected_dropin','directory_unsafe')

def check_state(s,expected,prior_paths=None):
    fixed={'LoadState':'loaded','ActiveState':'active','SubState':'running','Type':'simple','ExitType':expected,
           'KillMode':'control-group','Restart':'always','RestartUSec':'15s','NeedDaemonReload':'no','FragmentPath':str(BASE)}
    if any(s.get(k)!=v for k,v in fixed.items()) or not re.fullmatch(r'[1-9]\d*',s.get('MainPID','')) or not re.fullmatch(r'\d+',s.get('NRestarts','')):
        raise MaintenanceError('unexpected_unit')
    paths=s.get('DropInPaths','').split()
    actual=set(paths)
    wanted={str(RESIDENT)}|({str(OVERRIDE)} if expected=='cgroup' else set())
    if len(actual)!=len(paths) or not wanted<=actual or (expected=='main' and str(OVERRIDE) in actual):
        raise MaintenanceError('unexpected_dropin','required_path_mismatch')
    if any(path not in wanted and (not path.startswith(('/etc/systemd/system/','/run/systemd/system/','/usr/lib/systemd/system/','/lib/systemd/system/')) or '..' in Path(path).parts) for path in actual):
        raise MaintenanceError('unexpected_dropin','unrecognized_dropin_path')
    if prior_paths is not None and actual!=prior_paths:
        raise MaintenanceError('unexpected_dropin','dropin_set_changed')
    return actual

def verify():
    command('/usr/bin/systemd-analyze','verify','--man=no',str(BASE))

def sync_dir(path):
    descriptor=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(descriptor)
    finally:os.close(descriptor)

def write_exclusive(path,value,mode):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    with os.fdopen(fd,'wb') as f:f.write(value);f.flush();os.fsync(f.fileno())

def backup(base,resident):
    try:
        BACKUP.mkdir(mode=0o700,exist_ok=True);root_dir(BACKUP)
        if stat.S_IMODE(BACKUP.stat().st_mode)!=0o700:raise MaintenanceError('backup_failed')
        folder=Path(tempfile.mkdtemp(prefix='before-',dir=BACKUP))
        write_exclusive(folder/'gateway.service',base,0o600)
        write_exclusive(folder/'resident.conf',resident,0o600)
        write_exclusive(folder/'rollback.txt',b'Original zz-native-handoff.conf was absent. Remove only this new override and daemon-reload; do not restart the gateway.\n',0o600)
        sync_dir(folder);sync_dir(BACKUP)
    except Exception:raise MaintenanceError('backup_failed') from None

def maintain(mode):
    if mode not in ('inspect','apply') or os.geteuid()!=0:raise MaintenanceError('preflight_error')
    version=systemd_major();root_dir(DIR)
    base=root_file(BASE);resident=root_file(RESIDENT)
    exists=OVERRIDE.exists() or OVERRIDE.is_symlink()
    if exists and root_file(OVERRIDE)!=DESIRED:raise MaintenanceError('unexpected_dropin','override_content_mismatch')
    before=state();expected='cgroup' if exists else 'main';before_paths=check_state(before,expected)
    verify()
    if exists:return {'stage':'already_configured','systemd_major':version,'unit_policy_verified':True,'no_restart':True}
    if mode=='inspect':return {'stage':'inspect_verified','systemd_major':version,'unit_policy_verified':True,'no_restart':True}
    backup(base,resident)
    # Recheck after backup; fail closed if the effective unit changed concurrently.
    if state()!=before or root_file(BASE)!=base or root_file(RESIDENT)!=resident or OVERRIDE.exists() or OVERRIDE.is_symlink():
        raise MaintenanceError('unexpected_unit')
    created=False
    try:
        # Exclusive creation ensures a concurrent operator's file is never replaced.
        fd,tmp=tempfile.mkstemp(prefix='.handoff-',dir=DIR)
        try:
            with os.fdopen(fd,'wb') as f:
                f.write(DESIRED);f.flush();os.fchmod(f.fileno(),0o644);os.fsync(f.fileno())
            os.link(tmp,OVERRIDE,follow_symlinks=False);created=True
        finally:
            Path(tmp).unlink(missing_ok=True)
        sync_dir(DIR)
        verify()
        try:command('/usr/bin/systemctl','daemon-reload')
        except MaintenanceError:raise MaintenanceError('reload_failed') from None
        after=state()
        try:check_state(after,'cgroup',before_paths|{str(OVERRIDE)})
        except MaintenanceError:raise MaintenanceError('effective_policy_mismatch') from None
        if after['MainPID']!=before['MainPID'] or after['NRestarts']!=before['NRestarts']:
            raise MaintenanceError('effective_policy_mismatch')
        if root_file(BASE)!=base or root_file(RESIDENT)!=resident or root_file(OVERRIDE)!=DESIRED:
            raise MaintenanceError('effective_policy_mismatch')
        return {'stage':'configured_without_restart','systemd_major':version,'unit_policy_verified':True,'no_restart':True}
    except Exception as original:
        if created:
            try:
                if root_file(OVERRIDE)!=DESIRED:raise MaintenanceError('rollback_failed')
                OVERRIDE.unlink();sync_dir(DIR)
                command('/usr/bin/systemctl','daemon-reload')
                restored=state();check_state(restored,'main',before_paths)
                if restored['MainPID']!=before['MainPID'] or restored['NRestarts']!=before['NRestarts']:
                    raise MaintenanceError('rollback_failed')
            except Exception:raise MaintenanceError('rollback_failed') from None
        raise original

def remote_result(mode):
    try:return maintain(mode)
    except MaintenanceError as e:return {'stage':e.code,**({'detail':e.detail} if e.detail else {})}
    except (OSError,ValueError,subprocess.SubprocessError,IndexError):return {'stage':'preflight_error'}
