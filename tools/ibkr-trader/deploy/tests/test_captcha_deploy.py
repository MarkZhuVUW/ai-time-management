import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import importlib.util
spec=importlib.util.spec_from_file_location('configure_captcha',Path(__file__).parents[1]/'configure_captcha.py')
c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)

class CaptchaDeploymentTests(unittest.TestCase):
    def keys(self):return dict(zip(c.NAMES,("0xSyntheticPublic123456","0xSyntheticPrivate123456")))
    def test_preserves_other_environment_and_rotates_keys(self):
        old=b"RAD_PASSWORD=unchanged\nRAD_TURNSTILE_SECRET=old\n"
        new=c.env_bytes(old,self.keys())
        self.assertIn(b"RAD_PASSWORD=unchanged\n",new)
        self.assertNotIn(b"SECRET=old",new)
        self.assertEqual(c.env_bytes(new,self.keys()),new)
        for bad in ({},dict(zip(c.NAMES,("bad","bad"))),dict(zip(c.NAMES,("0xSyntheticPublic123456","0xBad\nINJECT=123456789")))):
            with self.assertRaises(ValueError):c.env_bytes(old,bad)
    def test_apply_and_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"environment";path.write_bytes(b"RAD_PASSWORD=unchanged\n");path.chmod(0o600)
            old=path.read_bytes()
            with patch.object(c,"restart"),patch.object(c,"health_matches",return_value=False):
                with self.assertRaises(RuntimeError):c.apply(self.keys(),path)
            self.assertEqual(path.read_bytes(),old)
            with patch.object(c,"restart") as restart,patch.object(c,"health_matches",return_value=True):
                c.apply(self.keys(),path)
                restart.assert_called_once()
                c.apply(self.keys(),path)
                restart.assert_called_once()
            self.assertEqual(path.read_bytes(),c.env_bytes(old,self.keys()))
            self.assertEqual(path.stat().st_mode&0o777,0o600)
