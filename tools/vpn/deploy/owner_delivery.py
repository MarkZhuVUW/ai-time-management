"""Encrypt owner credentials for private handoff; never print or persist plaintext in CI."""
import base64
import json
from pathlib import Path
import re
import subprocess

def encrypt_owner(token,revision,origin,recipient):
    if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}",token):raise ValueError("Invalid owner credential")
    if not re.fullmatch("[a-f0-9]{40}",revision) or not re.fullmatch(r"https://vpn-(?:[0-9]+-){3}[0-9]+\.sslip\.io",origin):raise ValueError("Invalid owner deployment identity")
    recipient=Path(recipient)
    if not recipient.is_file() or recipient.is_symlink() or recipient.stat().st_size>2048:raise ValueError("Invalid owner recipient")
    payload=json.dumps(dict(admin_token=token,revision=revision,origin=origin),separators=(",",":")).encode()
    result=subprocess.run(["openssl","pkeyutl","-encrypt","-pubin","-inkey",str(recipient),
        "-pkeyopt","rsa_padding_mode:oaep","-pkeyopt","rsa_oaep_md:sha256","-pkeyopt","rsa_mgf1_md:sha256"],
        input=payload,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15)
    if result.returncode or len(result.stdout)!=512:raise RuntimeError("Owner credential encryption failed")
    return base64.b64encode(result.stdout).decode("ascii")
