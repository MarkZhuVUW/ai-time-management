import hashlib,json,sys,tempfile,unittest,zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.release import build,verify,stage
class TestReleaseVerify(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name);self.archive=self.root/"release.zip"
        self.checksum=build(Path(__file__).resolve().parents[1],self.archive,"a"*40)["sha256"]
    def test_verify_stage(self):
        manifest,files=verify(self.archive,self.checksum)
        self.assertEqual(manifest["revision"],"a"*40)
        dest=self.root/"staged"
        self.assertFalse(stage(self.archive,self.checksum,dest)["deployed"])
        self.assertEqual((dest/"control/store.py").read_bytes(),files["control/store.py"])
        with self.assertRaises(ValueError):stage(self.archive,self.checksum,dest)
        with self.assertRaises(ValueError):verify(self.archive,"b"*64)
    def altered(self,name,value,extra=False):
        dest=self.root/"altered.zip"
        with zipfile.ZipFile(self.archive) as src,zipfile.ZipFile(dest,"w") as out:
            for i in src.infolist():out.writestr(i,value if i.filename==name and not extra else src.read(i))
            if extra:out.writestr(name,value)
        return dest,hashlib.sha256(dest.read_bytes()).hexdigest()
    def test_tampered_file(self):
        p,d=self.altered("control/store.py",b"tampered")
        with self.assertRaises(ValueError):verify(p,d)
    def test_unexpected_entry(self):
        p,d=self.altered("../escape",b"bad",True)
        with self.assertRaises(ValueError):stage(p,d,self.root/"bad-stage")
        self.assertFalse((self.root/"bad-stage").exists())
        self.assertFalse((self.root/"escape").exists())
    def test_symlink_entry(self):
        p=self.root/"symlink.zip"
        with zipfile.ZipFile(self.archive) as src,zipfile.ZipFile(p,"w") as out:
            for i in src.infolist():
                if i.filename=="control/store.py":i.external_attr=0o120777<<16
                out.writestr(i,src.read(i))
        with self.assertRaises(ValueError):verify(p,hashlib.sha256(p.read_bytes()).hexdigest())

    def test_malformed_manifest_is_rejected_without_staging(self):
        manifest,_=verify(self.archive,self.checksum)
        for bad in (None, [], {**manifest,"files":None}, {**manifest,"files":list(manifest["files"])},
                    {**manifest,"revision":123}, {**manifest,"extra":True},
                    {**manifest,"files":{**manifest["files"],"control/store.py":None}}):
            with self.subTest(manifest_type=type(bad).__name__):
                p,d=self.altered("MANIFEST.json",json.dumps(bad).encode())
                with self.assertRaises(ValueError):stage(p,d,self.root/"invalid")
                self.assertFalse((self.root/"invalid").exists())
                p.unlink()
    def test_corrupt_zip_with_valid_digest(self):
        p=self.root/"not.zip"
        p.write_bytes(b"not a zip")
        with self.assertRaises(ValueError):verify(p,hashlib.sha256(p.read_bytes()).hexdigest())
