"""Private owner handoff must decrypt only with the separate local private key."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import base64
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"))
from owner_delivery import encrypt_owner
class OwnerDeliveryTests(unittest.TestCase):
    def test_rsa_oaep_handoff_roundtrip_and_foreign_key_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);private=root/"private.pem";public=root/"public.pem";other=root/"other.pem"
            subprocess.run(["openssl","genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:4096","-out",str(private)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True)
            private.chmod(0o600)
            subprocess.run(["openssl","pkey","-in",str(private),"-pubout","-out",str(public)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True)
            subprocess.run(["openssl","genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:2048","-out",str(other)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True)
            other.chmod(0o600)
            token="synthetic_owner_"+"a"*40;revision="b"*40;origin="https://vpn-8-8-8-8.sslip.io"
            cipher=base64.b64decode(encrypt_owner(token,revision,origin,public),validate=True)
            self.assertEqual(len(cipher),512);self.assertNotIn(token.encode(),cipher)
            args=["openssl","pkeyutl","-decrypt","-inkey",str(private),"-pkeyopt","rsa_padding_mode:oaep","-pkeyopt","rsa_oaep_md:sha256","-pkeyopt","rsa_mgf1_md:sha256"]
            result=subprocess.run(args,input=cipher,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True)
            self.assertEqual(json.loads(result.stdout),dict(admin_token=token,revision=revision,origin=origin))
            args[4]=str(other)
            self.assertNotEqual(subprocess.run(args,input=cipher,stdout=subprocess.PIPE,stderr=subprocess.PIPE).returncode,0)
    def test_invalid_deployment_and_recipient_are_rejected(self):
        with self.assertRaises(ValueError):encrypt_owner("synthetic_"+"a"*32,"a"*40,"http://attacker.example","missing")
if __name__=="__main__":unittest.main()
