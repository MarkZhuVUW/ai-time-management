import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

HERE=Path(__file__).parent

def module(name,file):
    spec=importlib.util.spec_from_file_location(name,HERE/file)
    out=importlib.util.module_from_spec(spec);spec.loader.exec_module(out);return out
m=module('maintenance','rad-gateway-handoff-maintenance.py')
r=module('runner','run_rad_gateway_handoff.py')

class PolicyTests(unittest.TestCase):
    def test_version_gate(self):
        for text,wanted in [('systemd 249 (249.11)',False),('systemd 250 (250.1)',True),('systemd 255 (255.4)',True),('systemd unknown',False)]:
            with patch.object(m,'command',return_value=text):
                if wanted:self.assertGreaterEqual(m.systemd_major(),250)
                else:
                    with self.assertRaisesRegex(m.MaintenanceError,'unsupported_systemd'):m.systemd_major()
    def test_no_unrecognized_output_can_be_emitted(self):
        good={'stage':'configured_without_restart','systemd_major':255,'unit_policy_verified':True,'no_restart':True}
        self.assertEqual(r.valid(good),good)
        for bad in [dict(good,systemd_major='255'),dict(good,unexpected='private'),dict(good,no_restart=False),{'stage':'private'}, {'stage':'unexpected_unit','other':'private'}]:
            with self.assertRaises(ValueError):r.valid(bad)
    def test_nonroot_or_mode_denied(self):
        with patch.object(m.os,'geteuid',return_value=1000):
            self.assertEqual(m.remote_result('apply'),{'stage':'preflight_error'})
        with patch.object(m.os,'geteuid',return_value=0):
            self.assertEqual(m.remote_result('arbitrary'),{'stage':'preflight_error'})

class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.scratch=tempfile.TemporaryDirectory();self.addCleanup(self.scratch.cleanup)
        base=Path(self.scratch.name)/m.UNIT;directory=Path(str(base)+'.d');directory.mkdir()
        resident=directory/'resident.conf';resident.write_bytes(m.ORIGINAL_RESIDENT);base.write_bytes(b'[Service]\nType=simple\n')
        self.mode='main';self.calls=[];self.pid='21';self.restarts='0';self.force_fail=False
        patches=[patch.object(m,'BASE',base),patch.object(m,'DIR',directory),patch.object(m,'RESIDENT',resident),
                 patch.object(m,'OVERRIDE',directory/'zz-native-handoff.conf'),patch.object(m,'BACKUP',Path(self.scratch.name)/'backups'),
                 patch.object(m.os,'geteuid',return_value=0),patch.object(m,'root_dir'),patch.object(m,'root_file',side_effect=lambda p:p.read_bytes()),
                 patch.object(m,'systemd_major',return_value=255),patch.object(m,'state',side_effect=self.state),patch.object(m,'command',side_effect=self.command)]
        for p in patches:p.start();self.addCleanup(p.stop)
        self.verifier=patch.object(m,'verify',side_effect=lambda:self.calls.append('verify'));self.verifier.start();self.addCleanup(self.verifier.stop)
    def state(self):
        paths=str(m.RESIDENT)+(f' {m.OVERRIDE}' if self.mode=='cgroup' else '')
        return {'LoadState':'loaded','ActiveState':'active','SubState':'running','Type':'simple','ExitType':self.mode,'KillMode':'control-group','Restart':'always','RestartUSec':'15s','MainPID':self.pid,'NRestarts':self.restarts,'FragmentPath':str(m.BASE),'DropInPaths':paths,'NeedDaemonReload':'no'}
    def command(self,*args):
        self.assertEqual(args,('/usr/bin/systemctl','daemon-reload'));self.calls.append('reload')
        self.mode='cgroup' if m.OVERRIDE.exists() else 'main'
        return ''
    def test_inspect_is_read_only(self):
        self.assertEqual(m.remote_result('inspect')['stage'],'inspect_verified');self.assertFalse(m.OVERRIDE.exists());self.assertFalse(m.BACKUP.exists());self.assertEqual(self.calls,['verify'])
    def test_apply_backup_atomic_policy_and_no_restart(self):
        result=m.remote_result('apply');self.assertEqual(result['stage'],'configured_without_restart');self.assertTrue(result['no_restart']);self.assertEqual(m.OVERRIDE.read_bytes(),m.DESIRED);self.assertEqual(m.RESIDENT.read_bytes(),m.ORIGINAL_RESIDENT);self.assertEqual(self.calls,['verify','verify','reload'])
        folders=list(m.BACKUP.iterdir());self.assertEqual(len(folders),1);self.assertEqual((folders[0]/'resident.conf').read_bytes(),m.ORIGINAL_RESIDENT);self.assertTrue((folders[0]/'rollback.txt').is_file());self.assertEqual(m.remote_result('apply')['stage'],'already_configured');self.assertEqual(len(list(m.BACKUP.iterdir())),1)
    def test_existing_system_dropins_are_preserved_and_effective_policy_unchanged(self):
        real_state=self.state
        with patch.object(m,'state',side_effect=lambda: {**real_state(),'DropInPaths':real_state()['DropInPaths']+' /usr/lib/systemd/system/service.d/10-timeout-abort.conf'}):
            self.assertEqual(m.remote_result('apply')['stage'],'configured_without_restart')
        self.assertEqual(m.RESIDENT.read_bytes(),m.ORIGINAL_RESIDENT)
    def test_resident_comment_does_not_make_unrelated_config_change(self):
        modified=m.ORIGINAL_RESIDENT+b'# existing comment\n';m.RESIDENT.write_bytes(modified)
        self.assertEqual(m.remote_result('apply')['stage'],'configured_without_restart');self.assertEqual(m.RESIDENT.read_bytes(),modified)
    def test_unexpected_existing_override_not_overwritten(self):
        m.OVERRIDE.write_bytes(b'owner changes');self.assertEqual(m.remote_result('apply'),{'stage':'unexpected_dropin','detail':'override_content_mismatch'});self.assertEqual(m.OVERRIDE.read_bytes(),b'owner changes');self.assertFalse(m.BACKUP.exists())
    def test_unexpected_current_service_policy_refuses_change(self):
        before=self.state();before['Restart']='on-failure'
        with patch.object(m,'state',return_value=before):self.assertEqual(m.remote_result('apply'),{'stage':'unexpected_unit'})
        self.assertFalse(m.OVERRIDE.exists());self.assertFalse(m.BACKUP.exists())
    def test_verify_failure_after_write_rolls_back(self):
        with patch.object(m,'verify',side_effect=[None,m.MaintenanceError('verification_failed')]):
            self.assertEqual(m.remote_result('apply'),{'stage':'verification_failed'})
        self.assertFalse(m.OVERRIDE.exists());self.assertEqual(self.mode,'main');self.assertTrue(m.BACKUP.exists());self.assertEqual(self.calls,['reload'])
    def test_failed_effective_policy_rolls_back(self):
        before=self.state()
        # Before, after-backup, after-reload ineffective, after rollback.
        with patch.object(m,'state',side_effect=[before,before,before,before]):
            self.assertEqual(m.remote_result('apply'),{'stage':'effective_policy_mismatch'})
        self.assertFalse(m.OVERRIDE.exists());self.assertEqual(self.calls,['verify','verify','reload','reload'])
    def test_pid_change_is_not_reported_as_success(self):
        before=self.state();after=before|{'ExitType':'cgroup','DropInPaths':str(m.RESIDENT)+' '+str(m.OVERRIDE),'MainPID':'22'}
        with patch.object(m,'state',side_effect=[before,before,after,before|{'MainPID':'22'}]):
            self.assertEqual(m.remote_result('apply'),{'stage':'rollback_failed'})
        self.assertFalse(m.OVERRIDE.exists())

if __name__=='__main__':unittest.main()
