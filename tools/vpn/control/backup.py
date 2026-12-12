"""Local, consistent SQLite backups. Restore only into a NEW, offline database."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import stat
import tempfile
import time

MAX_BYTES=512*1024*1024
BACKUP_SECONDS=60
REQUIRED={"users","plans","subscriptions","receipts","devices","audit","customer_tokens"}
def secure_file(path):
    p=Path(path)
    if p.is_symlink() or not p.is_file():
        raise ValueError("Expected a regular file, not a symbolic link")
    if p.stat().st_size>MAX_BYTES: raise ValueError("Database exceeds backup size limit")
    if stat.S_IMODE(p.stat().st_mode)&0o077:
        raise ValueError("Database must be readable/writable only by its owner")
    return p

def connect_read(path,immutable=False):
    uri=path.resolve().as_uri()+"?mode=ro"+('&immutable=1' if immutable else '')
    c=sqlite3.connect(uri,uri=True,timeout=5)
    c.execute("PRAGMA trusted_schema=OFF")
    c.execute("PRAGMA query_only=ON")
    return c

def validate(c):
    if c.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
        raise ValueError("Database integrity check failed")
    if c.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Database foreign-key check failed")
    tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not REQUIRED.issubset(tables): raise ValueError("Not a VPN control database")
    if c.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view') OR sql LIKE 'CREATE VIRTUAL TABLE%'").fetchone():
        raise ValueError("Unexpected executable schema")
    return sorted(tables)

def digest(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(65536),b""): h.update(chunk)
    return h.hexdigest()

def reject_sidecars(path):
    for suffix in ("-wal","-shm","-journal"):
        p=Path(str(path)+suffix)
        if p.exists() or p.is_symlink():
            raise ValueError("Standalone database must not have SQLite sidecars")

@contextmanager
def verified_snapshot(source,expected,parent):
    if not isinstance(expected,str) or not re.fullmatch(r"[0-9a-f]{64}",expected):
        raise ValueError("Trusted backup checksum required")
    reject_sidecars(source)
    # Read precisely the bytes authenticated by the checksum, rather than
    # reopening the original filename as SQLite after verifying it.
    with tempfile.TemporaryDirectory(prefix=".vpn-restore-",dir=parent) as work:
        snapshot=Path(work)/"snapshot.sqlite3"
        h=hashlib.sha256()
        size=0
        with source.open("rb") as inp, snapshot.open("xb") as out:
            for chunk in iter(lambda:inp.read(65536),b""):
                size+=len(chunk)
                if size>MAX_BYTES: raise ValueError("Backup exceeds size limit")
                h.update(chunk)
                out.write(chunk)
        if h.hexdigest()!=expected: raise ValueError("Backup checksum mismatch")
        reject_sidecars(source)
        with snapshot.open("rb") as f: header=f.read(100)
        if len(header)!=100 or header[:16]!=b"SQLite format 3\x00" or header[18:20]!=b"\x01\x01":
            raise ValueError("Restore requires a standalone rollback-journal backup")
        yield snapshot

def copy_db(source,destination,expected=None,restore=False):
    src=secure_file(source)
    dest=Path(destination)
    if dest.exists() or dest.is_symlink() or not dest.parent.is_dir():
        raise ValueError("Destination must be a new file in an existing directory")
    reject_sidecars(dest)
    if not restore and expected is not None:
        raise ValueError("Checksum is only supported for restore")
    fd,tmp=tempfile.mkstemp(prefix=".vpn-db-",dir=dest.parent)
    os.close(fd)
    tmp=Path(tmp)
    try:
        if restore:
            with verified_snapshot(src,expected,dest.parent) as snapshot:
                tables=copy_contents(snapshot,tmp,restore=True)
        else:
            tables=copy_contents(src,tmp,restore=False)
        reject_sidecars(dest)
        os.link(tmp,dest)
        return {"mode":"restored_new_db" if restore else "backup","sha256":digest(dest),"bytes":dest.stat().st_size,
                "tables":tables,"customer_tokens_invalidated":restore,"deployed":False}
    finally:
        tmp.unlink(missing_ok=True)

def backup_progress(deadline,page_size,clock=None):
    clock=clock or time.monotonic
    def check(status,remaining,total):
        if clock()>=deadline:
            raise TimeoutError("SQLite backup deadline exceeded")
        if total*page_size>MAX_BYTES:
            raise ValueError("Database exceeds backup size limit")
    return check

def copy_contents(src,tmp,restore):
    deadline=time.monotonic()+BACKUP_SECONDS
    def expired():
        return int(time.monotonic()>=deadline)
    with closing(connect_read(src,immutable=restore)) as original:
        original.set_progress_handler(expired,1000)
        validate(original)
        page_size=original.execute("PRAGMA page_size").fetchone()[0]
        progress=backup_progress(deadline,page_size)
        # Reject an already oversized logical database, including committed WAL pages.
        progress(0,0,original.execute("PRAGMA page_count").fetchone()[0])
        with closing(sqlite3.connect(tmp,timeout=5)) as output:
            output.set_progress_handler(expired,1000)
            original.backup(output,pages=128,progress=progress,sleep=0.05)
            output.execute("PRAGMA trusted_schema=OFF")
            output.execute("PRAGMA journal_mode=DELETE")
            tables=validate(output)
            if tmp.stat().st_size>MAX_BYTES: raise ValueError('Backup exceeds size limit')
            if restore:
                # Do not resurrect a credential revoked after the snapshot.
                output.execute("DELETE FROM customer_tokens")
                if "account_codes" in tables: output.execute("DELETE FROM account_codes")
                if "passwords" in tables: output.execute("DELETE FROM passwords")
                output.commit()
            progress(0,0,output.execute("PRAGMA page_count").fetchone()[0])
    return tables

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    for action in ("backup","restore"):
        s=sub.add_parser(action);s.add_argument("source");s.add_argument("destination")
        if action=="restore": s.add_argument("--sha256",required=True)
    args=p.parse_args()
    try: print(json.dumps(copy_db(args.source,args.destination,getattr(args,"sha256",None),args.action=="restore"),indent=2))
    except (ValueError,OSError,sqlite3.Error) as e: p.exit(1,"Backup/restore rejected: "+type(e).__name__+"\n")
if __name__=="__main__":main()
