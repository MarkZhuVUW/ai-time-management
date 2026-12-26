"""Owner-requested narrow private Akahu versus actual calculator comparison.
Only encrypted output leaves the private host. No transaction or account values in CI logs.
"""
import base64
from collections import Counter, defaultdict
from decimal import Decimal
import unicodedata
import datetime as dt
import http.client
import hashlib
import gzip
import sqlite3
import importlib.util
import json
import os
import re
import socket
import ssl
import stat
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

SOURCE=Path('/opt/wealth-akahu/expense_service.py')
CREDENTIAL_FILE=Path('/etc/wealth-akahu/credentials.env')
SNAPSHOT_PATH=Path('/var/lib/wealth-akahu/history-v1.sqlite3')
PRIVATE_SNAPSHOT_PATH=Path('/var/lib/private/wealth-akahu/history-v1.sqlite3')
PRIVATE_ADDRESS='10.250.251.1' # existing owner-only private reverse proxy route


def bounds(start,end):
    if not (isinstance(start,str) and isinstance(end,str) and re.fullmatch(r'20\d\d-\d\d-\d\d',start) and re.fullmatch(r'20\d\d-\d\d-\d\d',end)):
        raise ValueError('invalid calendar range')
    a,b=dt.date.fromisoformat(start),dt.date.fromisoformat(end)
    if not 1<=(b-a).days<=4 or a.year!=b.year or a.month!=(b-dt.timedelta(days=1)).month or b>dt.date.today()+dt.timedelta(days=1):
        raise ValueError('invalid bounded range')
    return a,b


def read_setup():
    s=CREDENTIAL_FILE.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_mode & 0o077 or s.st_size>24_000:raise ValueError('unsafe setup')
    allowed={'AKAHU_APP_TOKEN','AKAHU_USER_TOKEN','AKAHU_MORTGAGE_REFS','AKAHU_RENT_RULES','WEALTH_PRIVATE_ORIGIN'}
    env={}
    for line in CREDENTIAL_FILE.read_text().splitlines():
        k,sep,v=line.partition('=')
        if sep and k in allowed and k not in env:env[k]=v
    if not all(env.get(x) for x in ('AKAHU_APP_TOKEN','AKAHU_USER_TOKEN','WEALTH_PRIVATE_ORIGIN')):raise ValueError('missing setup')
    u=urlsplit(env['WEALTH_PRIVATE_ORIGIN']);host=u.hostname
    if u.scheme!='https' or u.path not in ('','/') or u.query or u.fragment or u.port or u.username or not host or not re.fullmatch(r'[a-zA-Z0-9.-]+\.sslip\.io',host):raise ValueError('invalid private origin')
    return env,host


class ReportUnavailable(Exception):
    def __init__(self,category):self.category=category


def app_get(host,path):
    # Match the existing non-root ARM production probe exactly, including its
    # host validation and TLS trust. Only fixed error categories are exported.
    try:
        with socket.create_connection((PRIVATE_ADDRESS,443),timeout=30) as raw:
            with ssl.create_default_context().wrap_socket(raw,server_hostname=host) as tls:
                tls.sendall(("GET "+path+" HTTP/1.1\r\nHost: "+host+"\r\nSec-Fetch-Site: same-origin\r\nConnection: close\r\n").encode())
                response=http.client.HTTPResponse(tls);response.begin()
                if response.status!=200:raise ReportUnavailable('http_'+str(response.status) if 400<=response.status<=599 else 'http_other')
                data=response.read(3_000_001)
                if len(data)>3_000_000:raise ReportUnavailable('response_limit')
                if 'json' not in response.getheader('Content-Type','').lower():raise ReportUnavailable('content_type')
                value=json.loads(data)
                if not isinstance(value,dict):raise ReportUnavailable('shape')
                return value
    except ReportUnavailable:raise
    except ssl.SSLError:raise ReportUnavailable('tls') from None
    except TimeoutError:raise ReportUnavailable('timeout') from None
    except OSError:raise ReportUnavailable('network') from None
    except (ValueError,http.client.HTTPException):raise ReportUnavailable('parse') from None


def only_days(rows,start,end,keys):
    if not isinstance(rows,list):raise ValueError('invalid records')
    # Deliberately return no account/transaction identifiers, even aliases are not needed for display matching.
    result=[{k:row[k] for k in keys if k in row} for row in rows if isinstance(row,dict) and isinstance(row.get('date'),str) and start<=row['date']<end]
    if len(result)>500:raise ValueError('too many records')
    return result


def audit_source(start,end):
    a,b=bounds(start,end)
    if os.geteuid()!=0 or SOURCE.is_symlink() or not SOURCE.is_file():raise ValueError('invalid private host')
    env,_=read_setup()
    spec=importlib.util.spec_from_file_location('wealth_installed',SOURCE)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    # Use existing owner credentials in memory on the service host; never write or export them.
    client=mod.Akahu(env['AKAHU_APP_TOKEN'],env['AKAHU_USER_TOKEN'])
    record_keys=('date','bank','kind','description','category','amount','currency','merchant','group','targets','references','record')
    output={}
    try:
        accounts=client.get_accounts()
        transactions=client.get_transactions(mod.date_bounds(dt.datetime.combine(a,dt.time(),mod.NZ),dt.datetime.combine(b,dt.time(),mod.NZ)))
        if len(transactions)>500:raise ValueError('too many records')
        trace=mod.loan_review_payload(accounts,transactions,a.year,a.month,(),False,True)
        output['direct_akahu']=only_days(trace['rows'],start,end,record_keys)
    except Exception:
        output['direct_akahu']=None
    # Edge cannot access the owner-only report route. Do not retry this route
    # from the edge. Application verification is a separate authorized ARM read.
    return output


def audit_application(host,start,end):
    a,b=bounds(start,end)
    if not re.fullmatch(r'rad-trader\.[0-9-]+\.sslip\.io',host):raise ValueError('invalid private origin')
    record_keys=('date','bank','kind','description','category','amount','currency','merchant','group','targets','references','record')
    expense_keys=('date','category','group','merchant','amount','currency','refund','sourceBank')
    output={}
    for name,path,field,keys in (
        ('application_raw',f'/wealth-calculator/api/expenses?year={a.year}&record_review={a.month}','rows',record_keys),
        ('application_display',f'/wealth-calculator/api/expenses?year={a.year}','items',expense_keys),
    ):
        try:output[name]=only_days(app_get(host,path)[field],start,end,keys)
        except ReportUnavailable as e:output[name]=None;output[name+'_status']=e.category
        except (ValueError,KeyError,TypeError):output[name]=None;output[name+'_status']='projection'
    return output



def audit_stored(start,end):
    """Read the deployed app's own historical snapshot and compute its report
    with the installed version. No network, no direct Akahu request or cache write."""
    a,b=bounds(start,end)
    if os.geteuid()!=0 or SOURCE.is_symlink() or not SOURCE.is_file():raise ValueError('invalid service host')
    env,_=read_setup()
    raw_path=SNAPSHOT_PATH
    path=raw_path.resolve(strict=True)
    if path not in (raw_path,PRIVATE_SNAPSHOT_PATH) or not path.is_file() or raw_path.is_symlink():raise ValueError('unexpected private snapshot')
    spec=importlib.util.spec_from_file_location('wealth_installed',SOURCE)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    refs=mod.configured_refs(env.get('AKAHU_MORTGAGE_REFS',''))
    rules=mod.configured_rents(env.get('AKAHU_RENT_RULES',''))
    scope=hashlib.sha256(json.dumps([env['AKAHU_APP_TOKEN'],env['AKAHU_USER_TOKEN'],sorted(refs)]).encode()).hexdigest()
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5) as db:
        db.execute('PRAGMA query_only=ON')
        row=db.execute('SELECT snapshot FROM history WHERE year=? AND scope=?',(a.year,scope)).fetchone()
    if row is None:return {'stored_status':'snapshot_absent','stored_raw':None,'stored_display':None}
    snap=json.loads(row[0]);cutoff=snap.get('cutoff','')
    if not isinstance(cutoff,str) or cutoff<end:return {'stored_status':'snapshot_incomplete','stored_raw':None,'stored_display':None}
    accounts,transactions=snap['accounts'],snap['transactions']
    trace=mod.loan_review_payload(accounts,transactions,a.year,a.month,refs,False,True)
    report=mod.normalized_expenses(accounts,transactions,a.year,refs,rules)
    source_bytes=SOURCE.read_bytes()
    source_blob=hashlib.sha1(b'blob '+str(len(source_bytes)).encode()+b'\0'+source_bytes).hexdigest()
    return {'stored_status':'complete','installed_source_blob':source_blob,
            'stored_raw':only_days(trace['rows'],start,end,('date','bank','kind','description','category','amount','currency','merchant','group','targets')),
            'stored_display':only_days(report['items'],start,end,('date','category','group','merchant','amount','currency','refund','sourceBank'))}



# Inventory is merchant-group level, not a raw statement export. Only purchase
# descriptions with evidence of a merchant and fixed category counts leave the
# service host, and even those are encrypted with the one-time public cert.
RETAIL_WORDS=re.compile(r"\b(?:supermarket|grocer(?:y|ies)|foodie asian|yi cart|pak\s*n\s*save|woolworths|countdown|new world|freshchoice|four square|restaurant|cafe|takeaways?|doordash|uber eats|watercare|powershop|skinny|builders?|plumbers?|insurance|council rates)\b",re.I)
CARD_KINDS={"CREDIT CARD","DEBIT CARD","EFTPOS","CARD"}
SPECIAL_EXCLUDED={"投资","房贷及贷款还款","银行费用及利息","税费"}

def merchant_text(value):
    if not isinstance(value,str):return ""
    value=unicodedata.normalize("NFKC",value)
    value=re.sub(r"https?://\S+|\b[^\s@]+@[^\s@]+\.[^\s@]+", " ",value,flags=re.I)
    # Transaction, masked card and other numeric references are not merchant names.
    value=re.sub(r"\b(?:[A-Za-z]*\d[A-Za-z0-9-]{4,}|\d{3,})\b|[xX*•]{3,}\s*\d{1,4}", " ",value)
    return " ".join(value.split())[:110]

def source_category(t):
    return merchant_text((t.get('category') or {}).get('name')) or "未分类"

def source_group(t):
    return merchant_text((((t.get('category') or {}).get('groups') or {}).get('personal_finance') or {}).get('name'))

def merchant_evidence(t):
    name=merchant_text((t.get('merchant') or {}).get('name'))
    desc=merchant_text(t.get('description'))
    kind=merchant_text(t.get('type')).upper()
    meta=t.get('meta') or {}
    # Never export free-form bank particulars/code/reference. Only explicit
    # known retail words found there are retained as classification evidence.
    words=sorted({m.group(0).casefold() for key in ('particulars','code','reference')
                  for m in RETAIL_WORDS.finditer(str(meta.get(key) or ''))})
    return (name,desc,kind,source_category(t),source_group(t),', '.join(words))

def inventory_year(mod,year,snap,refs,rules):
    accounts,transactions=snap['accounts'],snap['transactions']
    if len(accounts)>100 or len(transactions)>40_000:raise ValueError('inventory bounds')
    source_counts=Counter(); kinds=Counter(); present=Counter(); by_label=defaultdict(list)
    focus=[]
    for t in transactions:
        day=mod.as_date(t.get('date'))
        if not day.startswith(str(year)+'-'):continue
        amount=mod.money(t.get('amount'))
        kind=merchant_text(t.get('type')).upper() or "unknown"
        category=source_category(t)
        source_counts[(kind,category,'out' if amount<0 else 'in' if amount>0 else 'zero')]+=1
        kinds[kind]+=1
        for key,exists in [('description',bool(t.get('description'))),('merchant_name',bool((t.get('merchant') or {}).get('name'))),
                           ('category_name',bool((t.get('category') or {}).get('name'))),
                           *[(f"meta_{key}",bool((t.get('meta') or {}).get(key))) for key in ('particulars','code','reference')]]:
            present[key]+=int(exists)
        if amount<0:
            label=mod.original_text(mod.safe_text(t.get('description'),'未提供商户'))
            by_label[(day,label)].append((amount,merchant_evidence(t)))
        if day=='2026-12-21' and abs(amount)==Decimal('170.72') and re.search(r'foodie\s+asian',str(t.get('description'))+' '+str((t.get('merchant') or {}).get('name')),re.I):
            e=merchant_evidence(t)
            focus.append({'kind':e[2],'merchant':e[0],'statement':e[1],'source_category':e[3],'source_group':e[4],'meta_retail':e[5],
                          'detail_fields_present':[key for key in ('particulars','code','reference') if (t.get('meta') or {}).get(key)]})
    report=mod.normalized_expenses(accounts,transactions,year,refs,rules)
    display_counts=Counter(); purchase_groups={}; focus_display=[]
    for item in report['items']:
        category=str(item.get('category') or '未分类')
        amount=Decimal(str(item.get('amount')))
        display_counts[category]+=1
        if amount<=0 or item.get('refund'):continue
        day,label=item['date'],item['merchant']
        matches=by_label.get((day,label),[])
        exact=[e for original,e in matches if -original==amount]
        unique=set(exact or [e for _,e in matches])
        evidence=next(iter(unique)) if len(unique)==1 else ("","","unmatched","","","")
        name,desc,kind,raw_cat,raw_group,meta_words=evidence
        # Separate finance/control flows in aggregate, not by personal payee.
        # Retain merchant evidence for actual visible consumption and plausible
        # card/explicit trade bill misclassifications in the excluded buckets.
        excluded="已剔除" in category
        has_retail=bool(RETAIL_WORDS.search(' '.join((name,desc,meta_words))))
        if category in SPECIAL_EXCLUDED or (excluded and not (kind in CARD_KINDS or has_retail)):continue
        business_likely=bool(name and name!=desc) or kind in CARD_KINDS or has_retail
        if not business_likely:name=desc=meta_words=""
        key=(merchant_text(category),raw_cat,raw_group,kind,name,desc,meta_words,str(item.get('currency') or ''))
        n,total=purchase_groups.get(key,(0,Decimal(0)))
        purchase_groups[key]=(n+1,total+amount)
        if day=='2026-12-21' and amount==Decimal('170.72') and re.search(r'foodie\s+asian',label,re.I):
            focus_display.append({'category':category,'group':merchant_text(item.get('group')),'statement':merchant_text(label)})
    groups=[dict(zip(('display_category','source_category','source_group','kind','merchant','statement','meta_retail','currency','count','total'),(*key,n,float(total))))
            for key,(n,total) in sorted(purchase_groups.items())]
    cash_counts=Counter(row['category'] for row in report['cashFlows'])
    return {'year':year,'cutoff':snap.get('cutoff'),'raw_count':sum(kinds.values()),'account_count':len(accounts),
            'transaction_accounts':report.get('transactionAccounts',0),'source_field_counts':dict(present),'raw_type_counts':dict(kinds),
            'raw_category_counts':[{'kind':k[0],'category':k[1],'direction':k[2],'count':v} for k,v in sorted(source_counts.items())],
            'display_category_counts':dict(display_counts),'cash_day_bucket_counts':dict(cash_counts),
            'purchase_groups':groups,'focus_source':focus,'focus_display':focus_display,
            'excluded_transfers':report.get('excludedTransfers',0),'excluded_financing':report.get('excludedFinancing',0)}

def audit_inventory():
    """Review all available snapshots for the current owner/account scope.
    No network calls, mutation, credentials or individual transaction IDs in output."""
    if os.geteuid()!=0 or SOURCE.is_symlink() or not SOURCE.is_file():raise ValueError('invalid service host')
    env,_=read_setup()
    raw_path=SNAPSHOT_PATH;path=raw_path.resolve(strict=True)
    if path not in (raw_path,PRIVATE_SNAPSHOT_PATH) or not path.is_file() or raw_path.is_symlink():raise ValueError('unexpected private snapshot')
    spec=importlib.util.spec_from_file_location('wealth_installed',SOURCE)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    refs=mod.configured_refs(env.get('AKAHU_MORTGAGE_REFS',''))
    rules=mod.configured_rents(env.get('AKAHU_RENT_RULES',''))
    scope=hashlib.sha256(json.dumps([env['AKAHU_APP_TOKEN'],env['AKAHU_USER_TOKEN'],sorted(refs)]).encode()).hexdigest()
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5) as db:
        db.execute('PRAGMA query_only=ON')
        rows=db.execute('SELECT year, snapshot FROM history WHERE scope=? ORDER BY year LIMIT 16',(scope,)).fetchall()
    if len(rows)>15:raise ValueError('inventory too many snapshots')
    years=[]
    for y,raw in rows:
        if not isinstance(y,int) or not 2000<=y<=dt.date.today().year or len(raw)>30_000_000:raise ValueError('inventory invalid snapshot')
        years.append(inventory_year(mod,y,json.loads(raw),refs,rules))
    data=SOURCE.read_bytes();blob=hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()
    return {'inventory_status':'complete' if years else 'snapshot_absent','installed_source_blob':blob,'years':years}


def encrypt(value,cert_pem):
    if not isinstance(cert_pem,bytes) or not 100<=len(cert_pem)<=5000:raise ValueError('invalid recipient')
    payload=json.dumps(value,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
    if value.get('inventory_status') is not None:
        if len(payload)>3_000_000:raise ValueError('oversized inventory')
        payload=gzip.compress(payload,mtime=0)
    if len(payload)>300_000:raise ValueError('oversized audit')
    with tempfile.TemporaryDirectory() as folder:
        cert=Path(folder)/'recipient.pem';cert.write_bytes(cert_pem)
        subprocess.run(['openssl','x509','-checkend','0','-noout','-in',str(cert)],capture_output=True,check=True,timeout=5)
        result=subprocess.run(['openssl','cms','-encrypt','-aes-256-gcm','-binary','-outform','DER',str(cert)],input=payload,capture_output=True,check=True,timeout=10)
        return result.stdout
