import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import install_novnc as vendor


class NovncTests(unittest.TestCase):
    def archive(self, target, extra=None, version=vendor.VERSION):
        files={'package/package.json':json.dumps({'name':'@novnc/novnc','version':version}).encode(),
               'package/core/rfb.js':b'official-library-fixture',
               'package/core/util/logging.js':b'logging-fixture','package/LICENSE.txt':b'license-fixture'}
        with tarfile.open(target,'w:gz') as archive:
            for name,content in files.items():
                member=tarfile.TarInfo(name);member.size=len(content)
                archive.addfile(member,io.BytesIO(content))
            if extra:
                member=tarfile.TarInfo(extra[0]);member.size=1
                if extra[1]:member.type=tarfile.SYMTYPE;member.linkname='/etc/passwd';member.size=0
                archive.addfile(member,None if extra[1] else io.BytesIO(b'x'))

    def test_pinned_package_keeps_runtime_and_license_without_executing_install_hooks(self):
        with tempfile.TemporaryDirectory() as folder:
            archive,target=Path(folder)/'package.tgz',Path(folder)/'installed'
            self.archive(archive)
            with patch.object(vendor,'download',side_effect=lambda url,digest,path,maximum:Path(path).write_bytes(archive.read_bytes())) as download:
                vendor.install(target)
            self.assertEqual(download.call_args.args[:2],(vendor.URL,vendor.SHA256))
            self.assertTrue((target/'core/rfb.js').is_file());self.assertTrue((target/'LICENSE.txt').is_file())

    def test_archive_links_traversal_duplicates_and_wrong_version_fail_before_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            archive,target=Path(folder)/'package.tgz',Path(folder)/'installed'
            for extra in [('package/../escape',False),('/package/absolute',False),
                          ('package/core/rfb.js',False),('package/core/link.js',True)]:
                self.archive(archive,extra)
                with self.assertRaises(RuntimeError):vendor.unpack(archive,target)
                self.assertFalse(target.exists())
            self.archive(archive,version='unreviewed')
            with self.assertRaises(RuntimeError):vendor.unpack(archive,target)
            self.assertFalse(target.exists())

    def test_digest_failure_preserves_existing_library(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'installed';target.mkdir();(target/'keep').write_text('old')
            with patch.object(vendor,'download',side_effect=RuntimeError('digest changed')):
                with self.assertRaises(RuntimeError):vendor.install(target)
            self.assertEqual((target/'keep').read_text(),'old')
