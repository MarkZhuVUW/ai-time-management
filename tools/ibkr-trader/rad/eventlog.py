"""Bounded, credential-free diagnostic events shared by the broker and HTTP server."""
import atexit
import json
import queue
import re
import threading
import time
from collections import deque
from contextvars import ContextVar
from contextlib import contextmanager
from pathlib import Path
try:
    import resource
except ImportError:  # Windows development workstation
    resource = None

EVENTS = frozenset("""http_response http_exception bridge_status bridge_submit bridge_error
sdk_connect sdk_connected sdk_error sdk_closed sdk_wait sdk_timeout sdk_thread_failed strategy_runner
account_authorized account_summary_end account_download_end account_subscription
account_snapshot account_read_failed account_selection_failed nav_missing cash_missing
client_event benchmark_fetch history_import flex_sync manual_preview_check manual_live_dryrun manual_live_permission manual_order_monitor tenant_slot captcha_verify auth_stage resident_reauth resident_identity reset_rpc memory_sample""".split())
FIELDS = frozenset("""status duration_ms code stage state route request_id error_type revision
account_count summary_count cash_count position_count handshake managed summary_done
download_done connected outcome method event client_id live_count delayed_count last_count quote_callbacks value_changed market_data_down pnl_count attempt rss_kib peak_rss_kib process_swap_kib available_kib total_kib swap_free_kib swap_total_kib threads""".split())
# Only fixed enum-like tokens and generated random request IDs are accepted; no free text.
TOKEN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_lock = threading.Lock()
_events = deque(maxlen=240)
_print_queue = queue.Queue(maxsize=512)
_writer_started = False

_writer_thread = None

def _writer():
    while True:
        line = _print_queue.get()
        try:
            if line is None:
                return
            print(line, flush=True)
        except Exception:
            pass  # A broken/closed log sink must never kill the writer.
        finally:
            _print_queue.task_done()

def _shutdown():
    # Drain and stop the writer before interpreter finalization, where a
    # daemon thread printing to stdout can abort the process.
    flush(timeout=1)
    try:
        _print_queue.put_nowait(None)
    except queue.Full:
        return
    if _writer_thread is not None:
        _writer_thread.join(timeout=1)

def flush(timeout=2):
    """Wait for queued event lines to print (tests/shutdown)."""
    deadline = time.monotonic() + timeout
    while _print_queue.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.005)

def _emit(line):
    global _writer_started, _writer_thread
    if not _writer_started:
        _writer_started = True
        _writer_thread = threading.Thread(target=_writer, name="rad-eventlog", daemon=True)
        _writer_thread.start()
        atexit.register(_shutdown)
    try:
        _print_queue.put_nowait(line)
    except queue.Full:
        pass  # Never block a request path on a full/blocked log sink.
_last = {}
_request_id=ContextVar('rad_request_id',default=None)

@contextmanager
def request_context(request_id):
    token=_request_id.set(request_id)
    try:yield
    finally:_request_id.reset(token)

def event(name, **fields):
    if name not in EVENTS:
        return
    data = {"event": name, "time": round(time.time(), 3)}
    request_id=_request_id.get()
    if request_id and TOKEN.fullmatch(request_id):data["request_id"]=request_id
    for key, value in fields.items():
        if key not in FIELDS:
            continue
        if type(value) is bool or type(value) is int:
            data[key] = value
        elif isinstance(value, str) and TOKEN.fullmatch(value):
            data[key] = value
    # Coalesce repetitive polling, but never suppress different outcomes.
    now = time.monotonic()
    key = (name, data.get("route"), data.get("state"), data.get("code"), data.get("stage"), data.get("status"), data.get("outcome"))
    with _lock:
        # Every failed HTTP request must retain its own correlation ID.
        coalesce = name in {"bridge_status","sdk_error"} or (name == "tenant_slot" and data.get("outcome") in {"restore_pending","resident_check_failed","background_read_failed"}) or (name == "http_response" and data.get("status",500) < 400)
        if coalesce and now - _last.get(key,-1000) < 2:
            return
        if len(_last) > 512:
            _last.clear()
        _last[key] = now
        _events.append(data)
        _emit("RAD_EVENT " + json.dumps(data, separators=(",",":"), ensure_ascii=True))

def recent():
    with _lock:
        return list(_events)


def memory_snapshot(read=lambda path: Path(path).read_text(), peak=None):
    """Linux process and host pressure metrics only, never command lines or account data."""
    fields = {"threads": threading.active_count()}
    if peak is None and resource is not None:
        peak = lambda: resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if peak is not None:
        fields["peak_rss_kib"] = int(peak())
    sources = (
        ("/proc/meminfo", {"MemAvailable": "available_kib", "MemTotal": "total_kib",
                          "SwapFree": "swap_free_kib", "SwapTotal": "swap_total_kib"}),
        ("/proc/self/status", {"VmRSS": "rss_kib", "VmSwap": "process_swap_kib"}),
    )
    for path, keys in sources:
        try:
            raw = read(path)
        except OSError:
            continue
        for line in raw.splitlines():
            key, _, value = line.partition(":")
            if key in keys and re.fullmatch(r"\s*\d+\s+kB\s*", value):
                fields[keys[key]] = int(value.split()[0])
    return fields


def sample_memory():
    try:
        fields = memory_snapshot()
        available, total = fields.get("available_kib"), fields.get("total_kib")
        outcome = "partial" if available is None or not total else "pressure" if available < total / 10 else "normal"
        event("memory_sample", outcome=outcome, **fields)
    except Exception as error:
        event("memory_sample", outcome="failed", error_type=type(error).__name__)


def start_memory_monitor(interval=60, stop=None):
    """One daemon per server process; bounded work and no per-request allocations."""
    stop = stop if stop is not None else threading.Event()
    def monitor():
        while not stop.is_set():
            sample_memory()
            if stop.wait(interval):
                break
    thread = threading.Thread(target=monitor, name="rad-memory-monitor", daemon=True)
    thread.start()
    return thread
