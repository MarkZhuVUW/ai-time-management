import importlib.util,json,subprocess,tempfile,unittest
from unittest.mock import patch
from pathlib import Path

spec=importlib.util.spec_from_file_location('audit',Path(__file__).with_name('wealth-narrow-record-audit.py'))
audit=importlib.util.module_from_spec(spec);spec.loader.exec_module(audit)
class AuditTest(unittest.TestCase):
    def test_narrow_bounds(self):
        self.assertEqual((audit.bounds('2025-06-08','2025-06-11')[1]-audit.bounds('2025-06-08','2025-06-11')[0]).days,3)
        for a,b in [('2025-06-01','2025-06-06'),('2025-06-30','2025-07-02'),('2025-06-02','2025-06-02'),('2025-6-01','2025-06-03'),('2099-01-01','2099-01-02')]:
            with self.assertRaises(ValueError):audit.bounds(a,b)
    def test_projection_narrow_no_ids(self):
        rows=[{'date':'2025-06-08','amount':42,'_account':'SYNTHETIC_PRIVATE_ACCOUNT','merchant':'fixture'}, {'date':'2025-06-11','amount':1}]
        self.assertEqual(audit.only_days(rows,'2025-06-08','2025-06-11',('date','amount','merchant')),[{'date':'2025-06-08','amount':42,'merchant':'fixture'}])
        with self.assertRaises(ValueError):audit.only_days(rows[:1]*501,'2025-06-08','2025-06-11',('date','amount'))
    def test_application_only_uses_private_report_and_no_credentials(self):
        with patch.object(audit,'app_get',side_effect=[{'rows':[{'date':'2025-06-09','amount':-42,'_account':'private'}]},{'items':[{'date':'2025-06-09','amount':42,'category':'fixture'}]}]) as request,patch.object(audit,'read_setup',side_effect=AssertionError('no credentials')):
            out=audit.audit_application('rad-trader.192-0-2-1.sslip.io','2025-06-08','2025-06-11')
            self.assertEqual(out['application_raw'],[{'date':'2025-06-09','amount':-42}]);self.assertEqual(out['application_display'],[{'date':'2025-06-09','amount':42,'category':'fixture'}]);self.assertEqual(request.call_count,2)
    def test_application_failure_is_fixed_category_and_partial_data_retained(self):
        with patch.object(audit,'app_get',side_effect=[audit.ReportUnavailable('http_403'),{'items':[]}]):
            out=audit.audit_application('rad-trader.192-0-2-1.sslip.io','2025-06-08','2025-06-11')
            self.assertEqual(out,{'application_raw':None,'application_raw_status':'http_403','application_display':[]})
    def test_ciphertext_only_and_decrypt_fixture(self):
        with tempfile.TemporaryDirectory() as folder:
            cert=Path(folder)/'public.pem';key=Path(folder)/'private.pem'
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(key),'-out',str(cert),'-days','1','-subj','/CN=Synthetic audit'],capture_output=True,check=True)
            fixture={'rows':[{'merchant':'SYNTHETIC_PRIVATE_FIXTURE','amount':42}]}
            ciphertext=audit.encrypt(fixture,cert.read_bytes());self.assertNotIn(b'SYNTHETIC_PRIVATE_FIXTURE',ciphertext)
            plain=subprocess.run(['openssl','cms','-decrypt','-binary','-inform','DER','-recip',str(cert),'-inkey',str(key)],input=ciphertext,capture_output=True,check=True).stdout
            self.assertEqual(json.loads(plain),fixture)
if __name__=='__main__':unittest.main()
