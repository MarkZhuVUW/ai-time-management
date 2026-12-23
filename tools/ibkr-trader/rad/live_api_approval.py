"""Consume a private, exact-account operator authorization exactly once."""
import json
import os
import re
import stat
from pathlib import Path

CONFIRMATION = "ENABLE LIVE MANUAL API"
MAX_AGE = 1800

def _inspect_live_api_approval(path, revision, account, now, *, consume):
    """No new network endpoint, no broker action and no credential storage.

    Only the existing service account can consume the root/operator-created
    0600 marker. Reject paper, stale, mismatched or ambiguous requests.
    """
    path=Path(path)
    if not isinstance(account,str) or not re.fullmatch(r"U[0-9]+",account):
        return False
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except OSError:
        return False
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode&0o077 or not 0<st.st_size<=4096:
            return False
        raw=os.read(fd,4097)
        value=json.loads(raw)
        if not isinstance(value,dict) or set(value)!={"revision","account","expires","confirmation"}:
            return False
        expires=value["expires"]
        if (type(expires) not in (int,float) or not now<expires<=now+MAX_AGE
                or value["revision"]!=revision or value["account"]!=account
                or value["confirmation"]!=CONFIRMATION):
            return False
        current=path.lstat()
        if (current.st_dev,current.st_ino)!=(st.st_dev,st.st_ino):
            return False
        # Consume before native action. An uncertain result is never retried.
        if consume:path.unlink()
        return True
    except (OSError,ValueError,TypeError,UnicodeError):
        return False
    finally:
        os.close(fd)


def pending_live_api_approval(path, revision, account, now):
    """Read the exact grant without consuming. Allows only a local identity handshake."""
    return _inspect_live_api_approval(path,revision,account,now,consume=False)

def claim_live_api_approval(path, revision, account, now):
    return _inspect_live_api_approval(path,revision,account,now,consume=True)
