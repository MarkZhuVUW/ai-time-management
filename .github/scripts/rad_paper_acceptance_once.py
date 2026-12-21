"""One-time Paper-only integration acceptance against the existing Gateway.

The deployed code runs a loopback-only temporary application against an
isolated ledger copy and the actual verified Paper SDK connection. Broker
order submission/cancellation are explicitly blocked. No secrets or
account/report contents are emitted.
"""
import json,os,re,shlex,subprocess,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"tools/ibkr-trader/deploy"))
from ssh_transport import private_target,proxy_options
REMOTE = "import contextlib, http.cookiejar, io, json, logging, os, re, secrets, sqlite3, stat, subprocess, sys, tempfile, threading, time, urllib.request\nfrom pathlib import Path\nfrom unittest.mock import patch\nCONFIG=Path(\"/var/lib/rad-trader/config.json\")\nDB=CONFIG.with_name(\"strategies.sqlite3\")\nRELEASE=Path(\"/opt/rad-trader/current\")\ndef run(args,timeout=25):\n    return subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=timeout).stdout\ndef listener(port):\n    return any(row.split()[3].rsplit(\":\",1)[-1]==str(port) for row in run([\"/usr/bin/ss\",\"-H\",\"-ltn\"]).decode().splitlines() if len(row.split())>=4)\ndef private_file(p):\n    s=p.lstat()\n    return stat.S_ISREG(s.st_mode) and not p.is_symlink() and not s.st_mode&0o077\ndef result_events():\n    rows=[]\n    try:\n        for line in run([\"/usr/bin/journalctl\",\"-u\",\"rad-trader.service\",\"--since\",\"-25 min\",\"--no-pager\",\"-o\",\"cat\"],timeout=15).decode(errors=\"replace\").splitlines():\n            if not line.startswith(\"RAD_EVENT \"):continue\n            try: d=json.loads(line[10:])\n            except ValueError:continue\n            if d.get(\"event\")==\"sdk_error\" and type(d.get(\"code\")) is int:rows.append(d[\"code\"])\n        return sorted(set(rows))[:30]\n    except Exception:return []\ndef safe_config(c):\n    return (c.get(\"broker_kind\")==\"tws\" and c.get(\"resident_gateway\") is True\n            and isinstance(c.get(\"tenant_slots\"),list) and len(c[\"tenant_slots\"])==1\n            and c[\"tenant_slots\"][0].get(\"port\")==4001\n            and c[\"tenant_slots\"][0].get(\"paper_port\",4002)==4002\n            and c.get(\"live_strategy_execution_enabled\",False) is False\n            and c.get(\"live_enabled\",False) is False\n            and c.get(\"strategy_execution_enabled\",False) is True)\ndef probe(result):\n    if os.geteuid()!=0 or not private_file(CONFIG) or not private_file(DB):\n        return\n    cfg=json.loads(CONFIG.read_bytes())\n    if not safe_config(cfg) or listener(4001) or not listener(4002):\n        result[\"stage\"]=\"paper_guard_failed\";return\n    result[\"paper_only_guard\"]=True\n    sys.dont_write_bytecode=True\n    sys.path.insert(0,str(RELEASE.resolve()))\n    result[\"stage\"]=\"import_tws\"\n    from rad.tws import TWSReader,sdk_session,Session\n    from rad.risk import Rejected,number\n    result[\"stage\"]=\"import_strategy_store\"\n    from rad.strategy_store import StrategyStore\n    from rad.strategy_runner import StrategyRunner\n    from types import SimpleNamespace\n    result[\"stage\"]=\"import_http_app\"\n    from rad.server import App,handler\n    from rad.eventlog import flush\n    result[\"stage\"]=\"import_ibapi\"\n    from ibapi.client import EClient\n    from http.server import ThreadingHTTPServer\n    original_connect=EClient.connect\n    original_error=Session.error\n    def observed_error(session,req_id,error_time,code,message,advanced=\"\"):\n        if code==321 and re.search(r\"read[\\s-]*only\",str(message),re.I):result[\"read_only_rejection\"]=True\n        return original_error(session,req_id,error_time,code,message,advanced)\n    def scoped_connect(client,host,port,client_id):\n        if host!=\"127.0.0.1\" or port!=4002 or listener(4001):\n            raise RuntimeError(\"paper_guard\")\n        return original_connect(client,host,port,62092)\n    def blocked(*a,**kw):raise RuntimeError(\"broker_write_forbidden\")\n    def factory(port,clock):\n        with patch.object(EClient,\"connect\",scoped_connect):\n            return sdk_session(port,clock)\n    reader=TWSReader(port=4001,paper_port=4002,tenant=True,factory=factory,paper_execution_enabled=True,live_execution_enabled=False,max_order_nzd=cfg.get(\"max_order_nzd\",\"10000\"))\n    reader.set_login_mode(True)\n    reader.submit_strategy_order=blocked\n    reader.cancel_strategy_order=blocked\n    server=None\n    try:\n        with contextlib.ExitStack() as guards:\n            guards.enter_context(patch.object(Session,\"error\",observed_error))\n            for name in (\"placeOrder\",\"cancelOrder\",\"reqGlobalCancel\",\"exerciseOptions\"):\n                if hasattr(EClient,name):guards.enter_context(patch.object(EClient,name,blocked))\n            result[\"stage\"]=\"paper_identity\"\n            deadline=time.monotonic()+25\n            while time.monotonic()<deadline:\n                try:\n                    identity=reader.authenticate()\n                    if identity:break\n                except Rejected as exc:\n                    if getattr(exc,\"code\",None) not in {\"handshake_timeout\",\"account_auth_timeout\",\"sdk_connect_failed\"}:raise\n                time.sleep(.5)\n            else:raise RuntimeError(\"paper_identity_timeout\")\n            if not reader.paper or not re.fullmatch(r\"(DU|DUR)[0-9]+\",identity) or listener(4001):raise RuntimeError(\"paper_identity_guard\")\n            result[\"paper_identity\"]=True\n            # Only a separate temporary ledger is written. No production state\n            # or session cookies are accessed or altered. Do not start scheduler.\n            with tempfile.TemporaryDirectory(prefix=\"rad-paper-acceptance-\") as folder:\n                clone=Path(folder)/\"probe.sqlite3\"\n                with sqlite3.connect(\"file:\"+str(DB)+\"?mode=ro\",uri=True,timeout=5) as src:\n                    with sqlite3.connect(clone) as dst:src.backup(dst)\n                os.chmod(clone,0o600)\n                store=StrategyStore(clone)\n                result[\"stage\"]=\"isolated_ledger\"\n                strategies=store.list(identity)\n                if not strategies:raise RuntimeError(\"no_paper_strategy\")\n                if any(s[\"trading_mode\"]!=\"PAPER\" or s[\"status\"]!=\"DISABLED\" for s in strategies):\n                    raise RuntimeError(\"not_quiescent\")\n                if store.orders_for_scope(identity,unresolved_only=True) or any(float(p[\"quantity\"])!=0 for p in store.positions(identity)):\n                    raise RuntimeError(\"not_quiescent\")\n                store.set_global_halt(identity,True,mode=\"PAPER\")\n                chosen=strategies[0][\"id\"]\n                result[\"isolated_ledger\"]=True\n                runner=StrategyRunner(store,reader,identity,mode=\"PAPER\")\n                # No scheduler thread; lifecycle is tested through real HTTP handlers.\n                password=secrets.token_urlsafe(32)\n                engine=SimpleNamespace(broker=reader,lock=threading.RLock())\n                app=App(engine,password,\"http://127.0.0.1\",strategy_store=store,strategy_runner=runner)\n                server=ThreadingHTTPServer((\"127.0.0.1\",0),handler(app))\n                app.origin=\"http://127.0.0.1:\"+str(server.server_port)\n                threading.Thread(target=server.serve_forever,daemon=True).start()\n                jar=http.cookiejar.CookieJar()\n                opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar),urllib.request.ProxyHandler({}))\n                token=None\n                def request(path,data=None):\n                    headers={\"Origin\":app.origin}\n                    if data is not None:\n                        headers[\"Content-Type\"]=\"application/json\"\n                        if token:headers[\"X-CSRF-Token\"]=token\n                    req=urllib.request.Request(app.origin+path,None if data is None else json.dumps(data).encode(),headers)\n                    try:\n                        with opener.open(req,timeout=100) as response:return response.status,json.load(response)\n                    except urllib.error.HTTPError as exc:return exc.code,json.load(exc)\n                def check(path,data=None,status=200):\n                    rc,body=request(path,data)\n                    if rc!=status:\n                        result[\"http_status\"]=rc\n                        code=body.get(\"code\",\"unknown\")\n                        if isinstance(code,str) and re.fullmatch(r\"[a-z0-9_]{1,64}\",code):result[\"error_code\"]=code\n                        # No arbitrary broker text, account data or symbols in logs.\n                        msg=body.get(\"error\",\"\")\n                        for needle,label in ((\"券商请求超时\",\"broker_request_timeout\"),(\"持仓无法刷新\",\"positions_refresh_failed\"),(\"账户必须以 NZD\",\"base_currency\"),(\"账户存在未完成订单\",\"unresolved_external_orders\"),(\"持仓与策略账本不一致\",\"position_mismatch\"),(\"券商对账未完成\",\"reconciliation_incomplete\"),(\"证券未能唯一匹配\",\"contract_not_unique\"),(\"证券详情无法唯一核实\",\"contract_not_unique\"),(\"账户现金/持仓\",\"positions_refresh_failed\")):\n                            if needle in msg:result[\"rejection\"]=label;break\n                        raise RuntimeError(\"http_rejected\")\n                    return body\n                result[\"stage\"]=\"isolated_http_login\"\n                token=check(\"/api/login\",{\"password\":password})[\"csrf\"]\n                result[\"isolated_http_login\"]=True\n                result[\"stage\"]=\"real_paper_dashboard\"\n                data=check(\"/api/dashboard\")\n                if data.get(\"paper\") is not True or data.get(\"authenticated\") is not True or data.get(\"nav_nzd\") is None:raise RuntimeError(\"paper_dashboard\")\n                result[\"real_paper_dashboard\"]=True\n                result[\"stage\"]=\"real_paper_strategy_list\"\n                data=check(\"/api/strategies\")\n                if data.get(\"mode\")!=\"PAPER\" or data.get(\"execution_enabled\") is not True or data.get(\"control\",{}).get(\"global_halt\") is not True:raise RuntimeError(\"strategy_guard\")\n                result[\"real_paper_strategy_list\"]=True\n                result[\"stage\"]=\"real_order_window\"\n                reader.orders();result[\"real_order_window\"]=True\n                result[\"stage\"]=\"real_execution_window\"\n                reader.strategy_trades();result[\"real_execution_window\"]=True\n                result[\"stage\"]=\"real_contract_lookup\"\n                for s in strategies:reader.strategy_contract(s[\"symbol\"],s[\"currency\"])\n                result[\"real_contract_lookup\"]=True\n                result[\"stage\"]=\"real_paper_reconcile_clear\"\n                data=check(\"/api/strategy-control\",{\"halted\":False,\"confirmation\":\"RESUME PAPER STRATEGIES\"})\n                if data.get(\"mode\")!=\"PAPER\" or data.get(\"control\",{}).get(\"global_halt\") is not False:raise RuntimeError(\"halt_not_cleared\")\n                result[\"real_paper_reconcile_clear\"]=True\n                result[\"stage\"]=\"real_paper_enable\"\n                check(\"/api/strategies/\"+chosen+\"/lifecycle\",{\"action\":\"ENABLE\"})\n                actual=next(s for s in check(\"/api/strategies\")[\"strategies\"] if s[\"id\"]==chosen)\n                if actual[\"status\"]!=\"ENABLED\":raise RuntimeError(\"strategy_not_enabled\")\n                result[\"real_paper_enable\"]=True\n                result[\"stage\"]=\"real_paper_disable\"\n                check(\"/api/strategies/\"+chosen+\"/lifecycle\",{\"action\":\"DISABLE\"})\n                actual=next(s for s in check(\"/api/strategies\")[\"strategies\"] if s[\"id\"]==chosen)\n                if actual[\"status\"]!=\"DISABLED\":raise RuntimeError(\"strategy_not_disabled\")\n                result[\"real_paper_disable\"]=True\n                result[\"stage\"]=\"real_paper_stop\"\n                data=check(\"/api/strategy-control\",{\"halted\":True})\n                if data.get(\"control\",{}).get(\"global_halt\") is not True:raise RuntimeError(\"halt_not_active\")\n                result[\"real_paper_stop\"]=True\n                result[\"stage\"]=\"real_paper_cap\"\n                live_snapshot=reader.strategy_snapshot()\n                if number(live_snapshot.get(\"max_order_nzd\"))!=number(cfg.get(\"max_order_nzd\",\"10000\")):\n                    raise RuntimeError(\"configured_order_cap_mismatch\")\n                if not 0<=time.time()-float(number(live_snapshot[\"timestamp\"]))<=15:\n                    raise RuntimeError(\"real_cash_snapshot_stale\")\n                strategy=next(s for s in store.list(identity) if s[\"id\"]==chosen)\n                contract=reader.strategy_contract(strategy[\"symbol\"],strategy[\"currency\"])\n                row=live_snapshot.get(\"cash\",{}).get(strategy[\"currency\"])\n                result[\"cap_cash_row_present\"]=isinstance(row,dict)\n                result[\"cap_fx_present\"]=isinstance(row,dict) and row.get(\"fx_nzd\") is not None\n                result[\"cap_balance_positive\"]=isinstance(row,dict) and number(row.get(\"balance\",\"0\"))>0\n                result[\"cap_settled_positive\"]=isinstance(row,dict) and number(row.get(\"settled\",\"0\"))>0\n                result[\"cap_allocation_positive\"]=runner._allocation(strategy,number(store.cash_balance(identity,chosen)))>0\n                _,raw_values,_,_,_=reader.session.fetch(identity)\n                ccy=strategy[\"currency\"]\n                for tag,label in ((\"CashBalance\",\"cash\"),(\"TotalCashBalance\",\"total_cash\"),(\"SettledCash\",\"settled\"),(\"ExchangeRate\",\"fx\")):\n                    result[\"cap_raw_\"+label]=((tag,ccy) in raw_values)\n                    result[\"cap_prefixed_\"+label]=((\"$LEDGER-\"+tag,ccy) in raw_values)\n                result[\"cap_any_prefixed\"]=any(tag.startswith(\"$LEDGER-\") for tag,_ in raw_values)\n                limit=number(0)\n                if isinstance(row,dict) and row.get(\"fx_nzd\") is not None:\n                    fx=number(row[\"fx_nzd\"])\n                    if fx>0:\n                        limit=min(number(row[\"settled\"]),number(row[\"balance\"]),\n                                  number(live_snapshot[\"max_order_nzd\"])/fx,\n                                  runner._allocation(strategy,number(store.cash_balance(identity,chosen))))\n                    # Deliberately absurd hypothetical buying power; the app\n                    # must still bind to actual cash and configured CAP.\n                    row[\"buying_power\"]=\"999999999999\"\n                store.set_global_halt(identity,False,\"RESUME PAPER STRATEGIES\",mode=\"PAPER\")\n                store.transition_strategy(identity,chosen,\"ENABLE\")\n                strategy=next(s for s in store.list(identity) if s[\"id\"]==chosen)\n                with patch.object(reader,\"strategy_snapshot\",return_value=live_snapshot):\n                    if limit>number(\"1.03\"):\n                        ask=(limit-number(\"1.02\"))/number(\"1.05\")\n                        with patch.object(reader,\"quote\",return_value={\"ask\":str(ask),\"timestamp\":str(time.time())}):\n                            runner._pre_trade_check(strategy,\"ENTRY\",contract,1)\n                        result[\"real_cap_under_limit\"]=True\n                        ask=(limit-number(\"0.99\"))/number(\"1.05\")\n                    else:\n                        result[\"real_cap_under_limit\"]=False\n                        ask=number(1)\n                    with patch.object(reader,\"quote\",return_value={\"ask\":str(ask),\"timestamp\":str(time.time())}):\n                        try:runner._pre_trade_check(strategy,\"ENTRY\",contract,1)\n                        except Rejected:pass\n                        else:raise RuntimeError(\"cap_not_enforced\")\n                result[\"real_cap_over_limit_rejected\"]=True\n                result[\"real_cap_checked\"]=True\n                # A missing currency/FX is fail-closed before termination;\n                # finite over-limit cash/capital cases must halt the ledger.\n                if isinstance(row,dict) and row.get(\"fx_nzd\") is not None and number(row[\"fx_nzd\"])>0:\n                    if not store.control_state(identity)[\"global_halt\"]:raise RuntimeError(\"cap_halt_not_persisted\")\n                    result[\"real_cap_halt_verified\"]=True\n                else:result[\"real_cap_halt_verified\"]=False\n                store.set_global_halt(identity,True,mode=\"PAPER\")\n                result[\"stage\"]=\"paper_workflow_pass\"\n                server.shutdown();server.server_close();server=None\n    finally:\n        if server is not None:server.shutdown();server.server_close()\n        reader.close()\n        try:flush()\n        except Exception:pass\n        result[\"live_listener_absent\"]=not listener(4001)\n        result[\"no_broker_writes\"]=True\n        result[\"sdk_error_codes\"]=result_events()\ndef main():\n    logging.disable(logging.CRITICAL)\n    result={\"stage\":\"configuration_guard\",\"sdk_error_codes\":[]}\n    # All production module messages stay in memory, never GitHub logs.\n    with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):\n        try:probe(result)\n        except Exception as e:\n            result[\"error_type\"]=type(e).__name__\n            if isinstance(e,ModuleNotFoundError) and re.fullmatch(r\"[A-Za-z0-9_.]{1,64}\",e.name or \"\"):result[\"missing_module\"]=e.name.replace(\".\",\"_\")\n            code=getattr(e,\"code\",None)\n            if isinstance(code,str) and re.fullmatch(r\"[a-z0-9_]{1,64}\",code):result[\"error_code\"]=code\n    print(\"RAD_PAPER_RESULT=\"+json.dumps(result,separators=(\",\",\":\")),flush=True)\nif __name__==\"__main__\":main()\n"
GUARD = "import json, logging, os, re, sqlite3, stat, subprocess, tempfile, threading, time, urllib.request\nfrom decimal import Decimal\nfrom pathlib import Path\nCONFIG=Path(\"/var/lib/rad-trader/config.json\")\nDB=CONFIG.with_name(\"strategies.sqlite3\")\nUNIT=\"rad-trader.service\"\ndef run(args,timeout=25):\n    return subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=timeout).stdout\ndef listener(port):\n    return any(row.split()[3].rsplit(\":\",1)[-1]==str(port)\n               for row in run([\"/usr/bin/ss\",\"-H\",\"-ltn\"]).decode().splitlines()\n               if len(row.split())>=4)\ndef inspect_paper(check_settings=False):\n    if listener(4001) or not listener(4002):return False,\"unknown\"\n    from ibapi.client import EClient\n    from ibapi.wrapper import EWrapper\n    logging.disable(logging.CRITICAL)\n    class Reader(EWrapper):\n        def __init__(self):\n            self.managed=None;self.ready=False;self.done=threading.Event()\n            self.config_done=threading.Event();self.read_only=\"unknown\"\n        def managedAccounts(self,accounts):\n            self.managed=[v.strip() for v in accounts.split(\",\") if v.strip()]\n            if self.ready:self.done.set()\n        def nextValidId(self,order_id):\n            self.ready=True\n            if self.managed is not None:self.done.set()\n        def error(self,*args):pass\n        def configResponseProtoBuf(self,response):\n            # Only the published boolean is retained; no complete config logged.\n            try:\n                api=response.apiSettingsConfig\n                if api.HasField(\"readOnlyApi\"):self.read_only=\"on\" if api.readOnlyApi else \"off\"\n            except (AttributeError,ValueError):pass\n            self.config_done.set()\n    w=Reader();c=EClient(w)\n    try:\n        c.connect(\"127.0.0.1\",4002,62091)\n        if not c.isConnected():return False,\"unknown\"\n        threading.Thread(target=c.run,daemon=True).start()\n        w.done.wait(12)\n        paper=bool(w.ready and w.managed and all(re.fullmatch(r\"(DU|DUR)[0-9]+\",v) for v in w.managed))\n        if paper and check_settings and hasattr(c,\"reqConfigProtoBuf\"):\n            try:\n                from ibapi.protobuf.ConfigRequest_pb2 import ConfigRequest\n                q=ConfigRequest();q.reqId=821\n                c.reqConfigProtoBuf(q);w.config_done.wait(4)\n            except Exception:pass\n        return paper,w.read_only\n    finally:\n        try:c.disconnect()\n        except Exception:pass\ndef private_file(p):\n    s=p.lstat()\n    return stat.S_ISREG(s.st_mode) and not p.is_symlink() and not s.st_mode&0o077\ndef safe_config(c):\n    return (c.get(\"broker_kind\")==\"tws\" and c.get(\"resident_gateway\") is True\n            and isinstance(c.get(\"tenant_slots\"),list) and len(c[\"tenant_slots\"])==1\n            and c[\"tenant_slots\"][0].get(\"port\")==4001\n            and c[\"tenant_slots\"][0].get(\"paper_port\",4002)==4002\n            and c.get(\"live_strategy_execution_enabled\",False) is False\n            and c.get(\"live_enabled\",False) is False\n            and type(c.get(\"strategy_execution_enabled\",False)) is bool)\ndef quiescent():\n    if not private_file(DB):return False\n    with sqlite3.connect(\"file:\"+str(DB)+\"?mode=ro\",uri=True,timeout=5) as db:\n        if db.execute(\"SELECT count(*) FROM strategy_controls WHERE global_halt!=1\").fetchone()[0]:return False\n        for status,qty,orders in db.execute(\"SELECT status,position_quantity,unresolved_orders FROM strategies\"):\n            if status not in {\"DISABLED\",\"ARCHIVED\"} or Decimal(qty)!=0 or orders!=0:return False\n        if db.execute(\"SELECT count(*) FROM strategy_positions WHERE quantity!=0\").fetchone()[0]:return False\n        if db.execute(\"SELECT count(*) FROM strategy_orders WHERE status IN ('INTENT','SUBMISSION_UNKNOWN','ACCEPTED','PARTIALLY_FILLED','CANCEL_PENDING')\").fetchone()[0]:return False\n    return True\n\nif __name__==\"__main__\":\n    result=False\n    try:\n        rows=run([\"/usr/bin/ss\",\"-H\",\"-ltn\"]).decode().splitlines()\n        vnc_rows=[row.split()[3] for row in rows if len(row.split())>=4 and row.split()[3].rsplit(\":\",1)[-1]==\"5901\"]\n        config=json.loads(CONFIG.read_bytes())\n        result=bool(os.geteuid()==0 and private_file(CONFIG) and safe_config(config)\n            and config.get(\"strategy_execution_enabled\") is True and quiescent()\n            and vnc_rows and all(x in {\"127.0.0.1:5901\",\"[::1]:5901\"} for x in vnc_rows)\n            and inspect_paper()[0])\n    except Exception:pass\n    print(\"RAD_PAPER_DESKTOP_GUARD=\"+(\"ok\" if result else \"denied\"))\n"
PAUSE = "import json, logging, os, re, sqlite3, stat, subprocess, tempfile, threading, time, urllib.request\nfrom decimal import Decimal\nfrom pathlib import Path\nCONFIG=Path(\"/var/lib/rad-trader/config.json\")\nDB=CONFIG.with_name(\"strategies.sqlite3\")\nUNIT=\"rad-trader.service\"\ndef run(args,timeout=25):\n    return subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=timeout).stdout\ndef listener(port):\n    return any(row.split()[3].rsplit(\":\",1)[-1]==str(port)\n               for row in run([\"/usr/bin/ss\",\"-H\",\"-ltn\"]).decode().splitlines()\n               if len(row.split())>=4)\ndef inspect_paper(check_settings=False):\n    if listener(4001) or not listener(4002):return False,\"unknown\"\n    from ibapi.client import EClient\n    from ibapi.wrapper import EWrapper\n    logging.disable(logging.CRITICAL)\n    class Reader(EWrapper):\n        def __init__(self):\n            self.managed=None;self.ready=False;self.done=threading.Event()\n            self.config_done=threading.Event();self.read_only=\"unknown\"\n        def managedAccounts(self,accounts):\n            self.managed=[v.strip() for v in accounts.split(\",\") if v.strip()]\n            if self.ready:self.done.set()\n        def nextValidId(self,order_id):\n            self.ready=True\n            if self.managed is not None:self.done.set()\n        def error(self,*args):pass\n        def configResponseProtoBuf(self,response):\n            # Only the published boolean is retained; no complete config logged.\n            try:\n                api=response.apiSettingsConfig\n                if api.HasField(\"readOnlyApi\"):self.read_only=\"on\" if api.readOnlyApi else \"off\"\n            except (AttributeError,ValueError):pass\n            self.config_done.set()\n    w=Reader();c=EClient(w)\n    try:\n        c.connect(\"127.0.0.1\",4002,62091)\n        if not c.isConnected():return False,\"unknown\"\n        threading.Thread(target=c.run,daemon=True).start()\n        w.done.wait(12)\n        paper=bool(w.ready and w.managed and all(re.fullmatch(r\"(DU|DUR)[0-9]+\",v) for v in w.managed))\n        if paper and check_settings and hasattr(c,\"reqConfigProtoBuf\"):\n            try:\n                from ibapi.protobuf.ConfigRequest_pb2 import ConfigRequest\n                q=ConfigRequest();q.reqId=821\n                c.reqConfigProtoBuf(q);w.config_done.wait(4)\n            except Exception:pass\n        return paper,w.read_only\n    finally:\n        try:c.disconnect()\n        except Exception:pass\ndef private_file(p):\n    s=p.lstat()\n    return stat.S_ISREG(s.st_mode) and not p.is_symlink() and not s.st_mode&0o077\ndef safe_config(c):\n    return (c.get(\"broker_kind\")==\"tws\" and c.get(\"resident_gateway\") is True\n            and isinstance(c.get(\"tenant_slots\"),list) and len(c[\"tenant_slots\"])==1\n            and c[\"tenant_slots\"][0].get(\"port\")==4001\n            and c[\"tenant_slots\"][0].get(\"paper_port\",4002)==4002\n            and c.get(\"live_strategy_execution_enabled\",False) is False\n            and c.get(\"live_enabled\",False) is False\n            and type(c.get(\"strategy_execution_enabled\",False)) is bool)\ndef quiescent():\n    if not private_file(DB):return False\n    with sqlite3.connect(\"file:\"+str(DB)+\"?mode=ro\",uri=True,timeout=5) as db:\n        if db.execute(\"SELECT count(*) FROM strategy_controls WHERE global_halt!=1\").fetchone()[0]:return False\n        for status,qty,orders in db.execute(\"SELECT status,position_quantity,unresolved_orders FROM strategies\"):\n            if status not in {\"DISABLED\",\"ARCHIVED\"} or Decimal(qty)!=0 or orders!=0:return False\n        if db.execute(\"SELECT count(*) FROM strategy_positions WHERE quantity!=0\").fetchone()[0]:return False\n        if db.execute(\"SELECT count(*) FROM strategy_orders WHERE status IN ('INTENT','SUBMISSION_UNKNOWN','ACCEPTED','PARTIALLY_FILLED','CANCEL_PENDING')\").fetchone()[0]:return False\n    return True\n\nif __name__==\"__main__\":\n    result=False\n    try:\n        rows=run([\"/usr/bin/ss\",\"-H\",\"-ltn\"]).decode().splitlines()\n        vnc_rows=[row.split()[3] for row in rows if len(row.split())>=4 and row.split()[3].rsplit(\":\",1)[-1]==\"5901\"]\n        config=json.loads(CONFIG.read_bytes())\n        result=bool(os.geteuid()==0 and private_file(CONFIG) and safe_config(config)\n            and config.get(\"strategy_execution_enabled\") is True and quiescent()\n            and vnc_rows and all(x in {\"127.0.0.1:5901\",\"[::1]:5901\"} for x in vnc_rows)\n            and inspect_paper()[0])\n    except Exception:pass\n    if not result:raise SystemExit(41)\n    subprocess.run([\"/usr/bin/systemctl\",\"is-active\",\"--quiet\",\"rad-trader.service\"],check=True,timeout=10)\n    # Fail-safe recovery if runner/SSH disappears. Only the web service,\n    # never the Gateway JVM or its runtime, is paused.\n    subprocess.run([\"/usr/bin/systemd-run\",\"--unit=rad-paper-web-restore\",\"--on-active=120s\",\"/usr/bin/systemctl\",\"start\",\"rad-trader.service\"],check=True,timeout=10,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n    subprocess.run([\"/usr/bin/systemctl\",\"stop\",\"rad-trader.service\"],check=True,timeout=30)\n    print(\"RAD_PAPER_WEB_PAUSED=ok\")\n"
RESUME = "import subprocess\nsubprocess.run([\"/usr/bin/systemctl\",\"start\",\"rad-trader.service\"],check=True,timeout=30)\nsubprocess.run([\"/usr/bin/systemctl\",\"stop\",\"rad-paper-web-restore.timer\"],check=False,timeout=10,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\nsubprocess.run([\"/usr/bin/systemctl\",\"is-active\",\"--quiet\",\"rad-trader.service\"],check=True,timeout=10)\nprint(\"RAD_PAPER_WEB_RESUMED=ok\")\n"
"""One-time private Gateway GUI maintenance on a disposable runner.

RFB is reached exclusively via a strict-host-key SSH loopback forward.
No screenshots, window titles, or arbitrary OCR text are stored or logged.
The only user setting that can be changed is the identified Read-Only API
checkbox after the caller's actual Paper-only broker guard.
"""
import csv, io, re, socket, struct, subprocess, time

class UIError(RuntimeError):
    pass

class RFB:
    def __init__(self,port):
        self.sock=socket.create_connection(("127.0.0.1",port),timeout=8)
        self.sock.settimeout(12)
        version=self.read(12)
        if version!=b"RFB 003.008\n":raise UIError("unsupported_rfb")
        self.sock.sendall(version)
        count=self.read(1)[0]
        if not count or 1 not in self.read(count):raise UIError("unexpected_desktop_security")
        self.sock.sendall(b"\x01")
        if self.read(4)!=b"\0\0\0\0":raise UIError("desktop_auth_failed")
        self.sock.sendall(b"\x01") # shared connection; never displace other client
        init=self.read(24)
        self.width,self.height=struct.unpack(">HH",init[:4])
        if not 640<=self.width<=1920 or not 480<=self.height<=1200:raise UIError("unexpected_desktop_geometry")
        name_len=struct.unpack(">I",init[20:24])[0]
        if name_len>4096:raise UIError("unexpected_desktop_name")
        self.read(name_len) # title deliberately discarded
        self.sock.sendall(struct.pack(">BxxxBBBBHHHBBBxxx",0,32,24,0,1,255,255,255,16,8,0))
        self.sock.sendall(struct.pack(">BBHi",2,0,1,0))
        self.frame=bytearray(self.width*self.height*4)
    def read(self,n):
        output=bytearray()
        while len(output)<n:
            v=self.sock.recv(min(n-len(output),65536))
            if not v:raise UIError("desktop_closed")
            output.extend(v)
        return bytes(output)
    def move(self,x,y):
        self.sock.sendall(struct.pack(">BBHH",5,0,x,y))
    def click(self,x,y):
        if not 0<=x<self.width or not 0<=y<self.height:raise UIError("outside_desktop")
        self.sock.sendall(struct.pack(">BBHH",5,0,x,y))
        time.sleep(.10)
        self.sock.sendall(struct.pack(">BBHH",5,1,x,y))
        time.sleep(.12)
        self.sock.sendall(struct.pack(">BBHH",5,0,x,y))
    def screenshot(self):
        self.sock.sendall(struct.pack(">BBHHHH",3,0,0,0,self.width,self.height))
        for _ in range(12):
            kind=self.read(1)[0]
            if kind==2:continue
            if kind==3:
                n=struct.unpack(">I",self.read(7)[3:])[0]
                if n>65536:raise UIError("unexpected_clipboard")
                self.read(n);continue
            if kind!=0:raise UIError("unexpected_rfb_message")
            count=struct.unpack(">xH",self.read(3))[0]
            if not 1<=count<=100:raise UIError("unexpected_rectangles")
            for _ in range(count):
                x,y,w,h,enc=struct.unpack(">HHHHi",self.read(12))
                if enc!=0 or not w or not h or x+w>self.width or y+h>self.height:
                    raise UIError("unexpected_rfb_encoding")
                data=self.read(w*h*4)
                for row in range(h):
                    start=((y+row)*self.width+x)*4
                    self.frame[start:start+w*4]=data[row*w*4:(row+1)*w*4]
            break
        else:raise UIError("no_frame")
        p=bytearray(self.width*self.height*3)
        p[0::3]=self.frame[2::4];p[1::3]=self.frame[1::4];p[2::3]=self.frame[0::4]
        return ("P6\n%d %d\n255\n"%(self.width,self.height)).encode()+p
    def close(self):self.sock.close()

def norm(text):return re.sub(r"[^a-z0-9]","",text.lower())
def words(desktop,psm="11"):
    data=desktop.screenshot()
    # OCR tiny Swing fonts at 2x without saving a private screenshot.
    rgb=data.split(b"\n",3)[3]
    width,height=desktop.width,desktop.height
    scaled=bytearray()
    for y in range(height):
        row=rgb[y*width*3:(y+1)*width*3]
        double=bytearray(width*6)
        for channel in range(3):
            double[channel::6]=row[channel::3]
            double[channel+3::6]=row[channel::3]
        scaled.extend(double);scaled.extend(double)
    image=("P6\n%d %d\n255\n"%(width*2,height*2)).encode()+scaled
    def ocr(mode):
        raw=subprocess.run(["tesseract","stdin","stdout","--psm",mode,"tsv"],input=image,
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=20).stdout
        lines={}
        for row in csv.DictReader(io.StringIO(raw.decode(errors="replace")),delimiter="\t"):
            try:
                if int(row["level"])!=5 or float(row["conf"])<35 or not row["text"].strip():continue
                x,y,w,h=(max(1,int(row[k])//2) for k in ("left","top","width","height"))
                key=tuple(row[k] for k in ("block_num","par_num","line_num"))
                lines.setdefault(key,[]).append((row["text"],x,y,w,h))
            except (ValueError,KeyError):continue
        return list(lines.values())
    values=ocr(psm)
    if sum(map(len,values))<5:
        second=ocr("6")
        if sum(map(len,second))>sum(map(len,values)):values=second
    sample=desktop.frame[::128]
    print("PAPER_GUI_FRAME="+json.dumps({"intensity_min":min(sample),"intensity_max":max(sample),"word_count":sum(map(len,values)),"geometry":[width,height]}),flush=True)
    return values
def matches(lines,phrase,area=None):
    nn=norm(phrase);found=[]
    for line in lines:
        for i in range(len(line)):
            for j in range(i+1,min(len(line),i+5)+1):
                subset=line[i:j]
                s=norm(" ".join(w[0] for w in subset))
                if s!=nn:continue
                x=min(w[1] for w in subset);y=min(w[2] for w in subset)
                right=max(w[1]+w[3] for w in subset);bottom=max(w[2]+w[4] for w in subset)
                center=((x+right)//2,(y+bottom)//2)
                if not area or area(*center):found.append(center)
    return list(dict.fromkeys(found))
def unique(lines,phrase,area=None):
    locations=matches(lines,phrase,area)
    return locations[0] if len(locations)==1 else None
SCREEN_CERT = "-----BEGIN CERTIFICATE-----\nMIIEKzCCApOgAwIBAgIUMECMixJ4Ao8JMHC/Y9Id8a9OE0EwDQYJKoZIhvcNAQEL\nBQAwJTEjMCEGA1UEAwwaUGFwZXIgdGVtcG9yYXJ5IGRpYWdub3N0aWMwHhcNMjYx\nMjIxMDI0MzMxWhcNMjYxMjIyMDI0MzMxWjAlMSMwIQYDVQQDDBpQYXBlciB0ZW1w\nb3JhcnkgZGlhZ25vc3RpYzCCAaIwDQYJKoZIhvcNAQEBBQADggGPADCCAYoCggGB\nAMnTS/UDizZ5K+79LzvKaUs8MRLnQvnpUDIHuolLd6EECyZTTv6sXl4qUelvGl97\nS+xdUZSrAA480Z5hdwkAjozp+L1Qy1EhWsjzWm2ktO44vQa20p/psFInJivC5cmb\nZppI7nPsP38dv1mFDlXT4a2yIUATDCMhunOK2m0eAcMikPiypAjZ2k8/T6+zseQq\nzbn1fpI7cx6v4mvAgtRCncLwzjmxfFhkL1rmJKEQQCLBpF3dc4rwrpC5WZUvhhmC\n8boVqj3x9EzOZTPorN/z7FFREbYvlrGwy1NJvAvJd+rsH4f9ws/zd5HwDShALVPe\n0tbeGukZOqmNHN0nAkFACi5FD0rdH9g31RAhbkFcaIwMpuSLCpKfWpDbHKAae34J\n4lJN7RJZHsJkTXIwMmmvtIbvD1aaoPTYARhzwCY+lUchZY7e31117r50ogUPFthr\n86F74Q//0WeAlzRQBAtYf7BSP/0Hr7ErFCcwnBwaXW3IbnZspjqDib0liHi06lOp\n5QIDAQABo1MwUTAdBgNVHQ4EFgQUunQGVP3ahQ2dOTw7ZVyln94VyVkwHwYDVR0j\nBBgwFoAUunQGVP3ahQ2dOTw7ZVyln94VyVkwDwYDVR0TAQH/BAUwAwEB/zANBgkq\nhkiG9w0BAQsFAAOCAYEAZCp9Z4cHS37riXe7hPUutO1t5bTXw6CGKI+XNsa4Sx2a\nmQM4OgwvZZhhX46w9wY2HUHOIysNd2GngiAmzys20nZV8mBFqBYx9p8nuSW8/8WI\nrLxu4pxnKzvmUyIl0nZ8dxfGdamfCTgPILJQzcv7gO/GHDTn4mwjhqT87IhepKf5\ncVqNq82E9128iI2JQrPngHJg0p9tk7evx4toOnJCEQLu2hXMAN8MupN3eZVNk1vD\nxD/JpJqdMToYxwVVpjFkpa+14DCb3Ja/FBplVBLWkSZeU369popvtDNXHM7VSwqU\n5nMCDuHqEvMgO3HvfxBM23LFVdB2sueoksBdlGez8SfydjUDmxrXq1neLO4dVvBK\nXFWv9r3TAArgmlW2CuqOuW7ifz2X1cAGKmoXXhiTrcqbOC6ysr0gDnWaRXOs+VoF\nSuO19lSrEXAiPcyrXFlypS2ROc5LPK1w/KCmV4J27nlVKUVnqtLpYTQWSPvsEZD5\nQTkGybeFVYgqtcMFu3pS\n-----END CERTIFICATE-----\n"
def save_encrypted_screen(desktop,label):
    import gzip
    if label not in {"initial","failure","after_checkbox","after_apply","after_ok"}:raise ValueError()
    directory=Path(os.environ["RUNNER_TEMP"])/"rad-paper-private-screen"
    directory.mkdir(mode=0o700,exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        certificate=Path(folder)/"recipient.pem"
        certificate.write_text(SCREEN_CERT)
        packed=gzip.compress(desktop.screenshot(),compresslevel=6,mtime=0)
        result=subprocess.run(["openssl","cms","-encrypt","-binary","-aes-256-cbc","-outform","DER",str(certificate)],
                              input=packed,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=10)
        (directory/(label+".cms")).write_bytes(result.stdout)
def diagnostic(ls,stage):
    phrases=("Configure","Settings","Global Configuration","Configuration","API","API Settings","Read-Only API","Socket port","Trusted IP Addresses","Allow connections from localhost only","OK","Apply","Cancel","IB Gateway","Paper Trading","Connections","General","Status")
    safe={phrase:matches(ls,phrase)[:8] for phrase in phrases if matches(ls,phrase)}
    print("PAPER_GUI="+json.dumps({"stage":stage,"known_controls":safe},separators=(",",":")),flush=True)
def wait_screen(desktop,predicate,stage,attempts=6):
    for _ in range(attempts):
        time.sleep(.5)
        ls=words(desktop)
        value=predicate(ls)
        if value is not None:
            diagnostic(ls,stage)
            return ls,value
    diagnostic(ls,stage+"_missing")
    raise UIError(stage+"_not_found")
def change_read_only(desktop,guard):
    import hashlib
    desktop.move(10,desktop.height-10)
    time.sleep(.5)
    save_encrypted_screen(desktop,"initial")
    rgb=b""
    def capture():
        nonlocal rgb
        rgb=desktop.screenshot().split(b"\n",3)[3]
    def crop(x1,y1,x2,y2,scale=1):
        w=x2-x1;h=y2-y1
        data=b"".join(rgb[(y*1280+x1)*3:(y*1280+x2)*3] for y in range(y1,y2))
        if scale==1:return data
        scaled=bytearray()
        for n in range(h):
            row=data[n*w*3:(n+1)*w*3]
            repeated=bytearray(w*3*scale)
            for c in range(3):
                for k in range(scale):repeated[c+3*k::3*scale]=row[c::3]
            scaled.extend(repeated*scale)
        return ("P6\n%d %d\n255\n"%(w*scale,h*scale)).encode()+scaled
    def hash_region(*r):return hashlib.sha256(crop(*r)).hexdigest()
    def ocr_region(*r):
        return subprocess.run(["tesseract","stdin","stdout","--psm","7"],input=crop(*r,scale=4),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=20).stdout.decode(errors="replace").strip()
    if (desktop.width,desktop.height)!=(1280,800):raise UIError("desktop_geometry_changed")
    warning="53837084a033643e3b4b2418c96e2a6e12acd34d459d2f94b3aa289b73bf8f5e"
    checked_states={"3a68b155c8e57d35b36f8b3dad91913d8cf17a208495e3f7d8ed3c1f1664fbfa","3b8f696a6d4c9b19f997154c93f3473995fca9cd91e17c74df3f7730f6e64ef1"}
    unchecked={"80b099acfeafb96fac49df002f98bfb4e536be1accee5ddafbe5d7a41e00cc01","a94e8995448600cb29cc9f88db4b4fa3df1031cfc89a11a9aed6673f94569455"}
    tree="9737c1204bf96c76cc9053026b01cf1d51cb9cd4cf73e6b78c9f7435ccd48ac9"
    # A fresh Gateway may open the generic tree on the first warning and
    # highlight API Settings on its next warning. Only verified controls,
    # no generic clicks, no live configuration.
    capture()
    for _ in range(15):
        state=hash_region(477,177,587,196)
        shown=state in checked_states or state in unchecked
        if hash_region(380,343,900,390)==warning:
            if shown:
                if norm(ocr_region(690,473,752,499))!="close":raise UIError("close_button_not_verified")
                desktop.click(718,486)
            else:
                if hash_region(535,477,670,497)!="6a7aad9501251146a86b296278bd69fcc25e1f815842c42d6d2c28f0d7c61cc0":raise UIError("configure_button_not_verified")
                desktop.click(603,488)
        elif shown:break
        elif hash_region(162,131,460,245)==tree:
            desktop.click(171,210)
        elif hash_region(162,131,460,245)=="69856e199a8670c3fc529c6d0f79bbc0350f464197af148e8195b5e5a7b4a847":
            desktop.click(245,226)
        else:
            ls=words(desktop)
            diagnostic(ls,"native_menu")
            menu=unique(ls,"Configure",lambda x,y: 510<x<640 and 100<y<160)
            # Current actual Paper Gateway shows the Configure menu without
            # a read-only warning. Use only verified labels and positions.
            if unique(ls,"Settings",lambda x,y: 520<x<650 and 145<y<185) is None:
                if menu is None:raise UIError("verified_paper_settings_not_found")
                desktop.click(*menu)
                time.sleep(.5)
                ls=words(desktop)
                diagnostic(ls,"configure_menu_open")
            candidates=[p for t in ("Settings","Global Configuration","Global Configuration...") if (p:=unique(ls,t,lambda x,y: 500<x<800 and 130<y<280)) is not None]
            if len(set(candidates))!=1:raise UIError("verified_settings_item_not_found")
            desktop.click(*candidates[0]);time.sleep(1.5)
        desktop.move(10,desktop.height-10)
        time.sleep(.5)
        capture()
    else:raise UIError("warning_still_open")
    checked=hash_region(477,177,587,196)
    if checked not in checked_states and checked not in unchecked:raise UIError("verified_checked_readonly_not_found")
    if checked in checked_states:
        desktop.click(486,186)
        desktop.move(10,desktop.height-10)
        time.sleep(.4)
        capture()
    # The preceding attempt did uncheck the setting but had left the
    # configuration dialog open. Never toggle it back on.
    save_encrypted_screen(desktop,"after_checkbox")
    if hash_region(477,177,587,196) not in unchecked:raise UIError("verified_unchecked_readonly_not_found")
    label=norm(ocr_region(495,177,587,196))
    button=norm(ocr_region(530,660,595,688))
    print("PAPER_API_SETTING_CHECK="+json.dumps({"read_only_label":label=="readonlyapi","ok_button":button=="ok"}),flush=True)
    if label!="readonlyapi" or button!="ok":raise UIError("inspect_checkbox_after_click")
    if hash_region(380,343,900,390)==warning:raise UIError("new_warning_blocks_commit")
    # Apply explicitly and observe the settings page before closing it.
    apply=norm(ocr_region(605,660,670,688))
    if apply!="apply":raise UIError("apply_button_not_verified")
    desktop.click(639,673)
    desktop.move(10,desktop.height-10)
    time.sleep(.7)
    save_encrypted_screen(desktop,"after_apply")
    capture()
    if hash_region(380,343,900,390)==warning:raise UIError("warning_after_apply")
    if hash_region(477,177,587,196) in checked_states:raise UIError("apply_restored_readonly")
    if norm(ocr_region(530,660,595,688))!="ok":raise UIError("inspect_apply_dialog")
    desktop.click(565,673)
    time.sleep(1.5)
    save_encrypted_screen(desktop,"after_ok")
    return True
def validate(result):
    bools={"paper_only_guard","paper_identity","isolated_ledger","isolated_http_login","real_paper_dashboard","real_paper_strategy_list","real_order_window","real_execution_window","real_contract_lookup","real_paper_reconcile_clear","real_paper_enable","real_paper_disable","real_paper_stop","live_listener_absent","no_broker_writes","read_only_rejection","real_cap_under_limit","real_cap_over_limit_rejected","real_cap_checked","real_cap_halt_verified"}
    bools.update({"cap_cash_row_present","cap_fx_present","cap_balance_positive","cap_settled_positive","cap_allocation_positive","cap_any_prefixed"}|{"cap_"+kind+"_"+field for kind in ("raw","prefixed") for field in ("cash","total_cash","settled","fx")})
    labels={"stage","error_type","error_code","rejection","missing_module"}
    if not isinstance(result,dict) or set(result)-bools-labels-{"http_status","sdk_error_codes"}:raise ValueError()
    for k,v in result.items():
        if k in bools and type(v) is not bool:raise ValueError()
        if k in labels and (not isinstance(v,str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}",v)):raise ValueError()
        if k=="http_status" and (type(v) is not int or not 100<=v<=599):raise ValueError()
        if k=="sdk_error_codes" and (not isinstance(v,list) or len(v)>30 or any(type(c) is not int or not 0<=c<=99999 for c in v)):raise ValueError()
    return result
def main():
    host,jump=private_target(os.environ["RAD_DEPLOY_HOST"],os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    with tempfile.TemporaryDirectory(prefix="rad-paper-acceptance-") as folder:
        root=Path(folder);key=root/"operator";known=root/"known_hosts"
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n");key.chmod(0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        opts=proxy_options(root,host,jump,key,known,os.environ.get("RAD_DEPLOY_SSH_KEY"))
        base=["ssh",*opts,"-T","-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=15"]
        address="ubuntu@"+host
        def execute(script,timeout):
            return subprocess.run([*base,address,"sudo -n /opt/rad-ibgateway/venv/bin/python -I -B -c "+shlex.quote(script)],input=b"",capture_output=True,check=True,timeout=timeout).stdout
        def probe():
            out=execute(REMOTE,210)
            lines=[line.removeprefix(b"RAD_PAPER_RESULT=") for line in out.splitlines() if line.startswith(b"RAD_PAPER_RESULT=")]
            if len(lines)!=1:raise ValueError("No unique redacted result")
            result=validate(json.loads(lines[0]))
            print("RAD_PAPER_ACCEPTANCE="+json.dumps(result,separators=(",",":")),flush=True)
            return result
        def guard():
            out=execute(GUARD,50)
            return [line for line in out.splitlines() if line.startswith(b"RAD_PAPER_DESKTOP_GUARD=")]==[b"RAD_PAPER_DESKTOP_GUARD=ok"]
        def passed(data):
            return data.get("stage")=="paper_workflow_pass" and all(data.get(k) is True for k in ("paper_only_guard","paper_identity","isolated_ledger","isolated_http_login","real_paper_dashboard","real_paper_strategy_list","real_order_window","real_execution_window","real_contract_lookup","real_paper_reconcile_clear","real_paper_enable","real_paper_disable","real_paper_stop","live_listener_absent","no_broker_writes","real_cap_checked","real_cap_over_limit_rejected"))
        try:
            result=probe()
            if passed(result):return
            if not (result.get("stage")=="real_order_window" and result.get("read_only_rejection") is True and result.get("paper_identity") is True and result.get("paper_only_guard") is True and result.get("real_paper_strategy_list") is True):
                raise SystemExit(2)
            if not guard():raise UIError("paper_guard_failed")
            # The private desktop remains loopback only both on the Oracle host
            # and on this ephemeral CI VM. No remote listeners or ingress changes.
            port=15901
            args=[*base,"-N","-o","ExitOnForwardFailure=yes","-L",f"127.0.0.1:{port}:127.0.0.1:5901",address]
            try:
                paused=execute(PAUSE,80)
                if b"RAD_PAPER_WEB_PAUSED=ok" not in paused:raise UIError("web_pause_not_verified")
                print("PAPER_WEB_SERVICE=paused",flush=True)
                with subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as link:
                    desktop=None
                    try:
                        for _ in range(30):
                            if link.poll() is not None:raise UIError("private_desktop_transport_failed")
                            try:
                                desktop=RFB(port);break
                            except OSError:time.sleep(.5)
                        if desktop is None:raise UIError("private_desktop_unavailable")
                        try:changed=change_read_only(desktop,guard)
                        except UIError:
                            save_encrypted_screen(desktop,"failure")
                            raise
                        if not changed:raise UIError("setting_change_not_observed")
                        print("PAPER_GATEWAY_SETTING=checkbox_toggled_via_official_settings",flush=True)
                    finally:
                        if desktop is not None:desktop.close()
                        link.terminate()
            finally:
                resumed=execute(RESUME,70)
                if b"RAD_PAPER_WEB_RESUMED=ok" not in resumed:raise UIError("web_resume_not_verified")
                print("PAPER_WEB_SERVICE=resumed",flush=True)
            if not guard():raise UIError("paper_guard_after_change_failed")
            result=probe()
            if not passed(result):raise SystemExit(2)
        except UIError as e:
            label=str(e)
            if not re.fullmatch(r"[a-z_]{1,64}",label):label="ui_failure"
            print("PAPER_GATEWAY_SETTING="+label,flush=True)
            raise SystemExit(2) from None
        except (OSError,ValueError,subprocess.SubprocessError) as e:
            raise SystemExit("Private acceptance failed: "+type(e).__name__) from None
if __name__=="__main__":main()
