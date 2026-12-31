"""Browser-level regression: real cross-origin requests, GTFS ZIP and UI."""
import argparse
import datetime as dt
import io
import json
import shutil
import tempfile
import threading
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright, expect

SITE = Path(__file__).resolve().parents[1] / "site"
TODAY = dt.datetime.now(ZoneInfo("Pacific/Auckland")).date()
# Ordinary-service synthetic journeys must not depend on the CI calendar.
FIXTURE_NOW = dt.datetime(2027, 2, 3, 0, 1, tzinfo=ZoneInfo("Pacific/Auckland"))
FIXTURE_DAY = FIXTURE_NOW.date()

def fixture(departure, day):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("routes.txt", "route_id,route_short_name,route_type\nh,HOBS,4\nw,WSTH,4\n")
        z.writestr("stops.txt", "stop_id,stop_name\nh,Hobsonville Point Ferry\nw,West Harbour Ferry\nc,Downtown Ferry Terminal\n")
        z.writestr("trips.txt", "route_id,service_id,trip_id\nh,s,hc\nh,s,ch\nw,s,wc\nw,s,cw\n")
        times = "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        for trip, origin, dest in [("hc","h","c"),("ch","c","h"),("wc","w","c"),("cw","c","w")]:
            times += f"{trip},{departure}:00,{departure}:00,{origin},1\n{trip},23:55:00,23:55:00,{dest},2\n"
        z.writestr("stop_times.txt", times)
        z.writestr("calendar.txt", "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                   f"s,1,1,1,1,1,1,1,{day:%Y%m%d},{day+dt.timedelta(days=40):%Y%m%d}\n")
    return buf.getvalue()

def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"

def run(engine, live=False):
    state = {"version": 1, "down": False}
    test_day = TODAY if live else FIXTURE_DAY
    class Feed(BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.respond(False)
        def do_GET(self):
            self.respond(True)
        def respond(self, body):
            # Real browser CORS rejection on the official path, not a JS mock.
            direct = self.path == "/direct.zip"
            data = fixture("07:00" if state["version"] == 1 else "08:15", test_day)
            self.send_response(503 if state["down"] and not direct else 200)
            if not direct:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Expose-Headers", "ETag")
            self.send_header("ETag", f'"v{state["version"]}"')
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if body:
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
    feed, feed_url = serve(Feed)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(SITE, root, dirs_exist_ok=True)
        if not live:
            gtfs = root / "gtfs.mjs"
            gtfs.write_text(gtfs.read_text().replace("https://gtfs.at.govt.nz/gtfs.zip", feed_url + "/direct.zip"))
            worker = root / "gtfs-worker.mjs"
            worker.write_text(worker.read_text().replace(
                "https://storage.googleapis.com/mobilitydata-datasets-prod/mdb-1029/latest.zip",
                feed_url + "/mirror.zip"))
            (root / "realtime-config.mjs").write_text("export const endpoint='./fixture-realtime';\n")
        class App(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(root), **kwargs)
            def do_GET(self):
                if self.path == "/fixture-realtime" and not live:
                    stamp = int(FIXTURE_NOW.timestamp())
                    trip = {"trip_id": "hc", "route_id": "h", "start_date": test_day.strftime("%Y%m%d")}
                    payload = {
                        "trips": {"header": {"timestamp": stamp}, "entity": [None, {
                            "trip_update": {"trip": trip, "stop_time_update": [None, {
                                "stop_sequence": 1, "departure": {"time": "99999999999999"}
                            }]}
                        }]},
                        "alerts": {"header": {"timestamp": stamp}, "entity": [None, {
                            "alert": {"informed_entity": {}, "header_text": {"translation": {}}}
                        }, {
                            "alert": {"informed_entity": [{"route_type": 4}],
                                      "header_text": {"translation": [None, {"language": "en", "text": "Fixture service alert"}]}}
                        }]},
                    }
                    if state["version"] == 2:
                        payload["trips"]["entity"].append({"trip_update": {
                            "trip": {"trip_id": "wc", "route_id": "w", "start_date": test_day.strftime("%Y%m%d")},
                            "stop_time_update": [{"stop_sequence": 1, "departure": {"delay": 300}}]
                        }})
                    body = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                super().do_GET()

            def end_headers(self):
                self.send_header("Cache-Control", "no-store")
                super().end_headers()
        app, app_url = serve(App)
        try:
            with sync_playwright() as p:
                browser = getattr(p, engine).launch()
                context = browser.new_context(**p.devices["iPhone 15"], service_workers="block")
                page = context.new_page()
                if not live:
                    page.clock.set_fixed_time(FIXTURE_NOW)
                if live:
                    page.on("console", lambda m: print(f"browser {m.type}: {m.text}"))
                    page.on("requestfailed", lambda r: print(f"request failed: {r.url} {r.failure}"))
                page.goto(app_url + "/")
                status, button = page.locator("#dataStatus"), page.locator("#refresh")
                expect(button).to_be_enabled(timeout=165000)
                if live:
                    value = status.inner_text()
                    assert "Downloaded from AT just now" in value or "AT mirror downloaded" in value, value
                    # A verified holiday with zero sailings is valid, not a feed failure.
                    # Compare the rendered table against today's parsed official data.
                    schedule = page.evaluate("JSON.parse(localStorage.getItem('ferry-schedule-v3'))")
                    assert schedule and TODAY.isoformat() in schedule["days"], value
                    assert "AT GTFS schedule" in value, value
                    today_rows = schedule["days"][TODAY.isoformat()]
                    # Date-specific published operator exceptions override stale GTFS.
                    day = TODAY.isoformat()
                    reduced = day in {"2026-12-29", "2026-12-30", "2026-12-31", "2027-01-05", "2027-01-06", "2027-01-07", "2027-01-08"}
                    closed = day in {"2026-12-25", "2026-12-26", "2026-12-27", "2026-12-28", "2027-01-01", "2027-01-02", "2027-01-03", "2027-01-04", "2027-01-09", "2027-01-10"}
                    expected = sum(r["direction"] == "city" and r["route"] == "HOBS" for r in today_rows) if day != "2026-12-25" else 0
                    expected += 6 if reduced else 0 if closed else sum(r["direction"] == "city" and r["route"] == "WSTH" for r in today_rows)
                    expect(page.locator("#table .trip")).to_have_count(expected)
                    if expected == 0:
                        expect(page.locator("#table .empty")).to_have_count(2)
                    print(f"{engine} real AT/mirror fetch: {value}")
                else:
                    expect(status).to_contain_text("AT mirror downloaded")
                    expect(page.locator("#table")).to_contain_text("07:00")
                    # A malformed live trip must never erase the ordinary timetable or
                    # prevent another, valid service alert from rendering.
                    expect(status).to_contain_text("Live trip feed available")
                    expect(page.locator("#alerts")).to_contain_text("Fixture service alert")
                    expect(page.locator("#table")).to_contain_text("Scheduled · live status unknown")
                    expect(page.locator("#next .trip")).to_have_count(6)
                    page.locator("#home").click()
                    expect(page.locator("#next .trip")).to_have_count(6)
                    page.locator("#city").click()
                    expect(page.locator("input[type=date]")).to_have_count(0)
                    expect(page.locator("#calendarDays .calendarDay.selected")).to_have_count(1)
                    # The month, selected date and displayed sailings must stay in sync.
                    page.locator("#nextMonth").click()
                    expect(page.locator("#calendarDays .selected")).to_have_attribute("aria-label", "2027-03-01")
                    expect(page.locator("#tableDate")).to_have_attribute("datetime", "2027-03-01")
                    expect(page.locator("#tableDate")).to_contain_text("1 Mar 2027")
                    page.locator("#prevMonth").click()
                    expect(page.locator("#calendarDays .selected")).to_have_attribute("aria-label", test_day.isoformat())
                    row = page.locator("#table .trip").first
                    assert row.inner_text().count("07:00") == row.inner_text().count("23:55") == 1
                    assert "West Harbour" not in row.inner_text()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                    available = page.locator("#calendarDays .calendarDay:not(.selected):not(:disabled)")
                    if available.count():
                        target = available.first
                        target_label = target.get_attribute("aria-label")
                        target.click()
                        expect(page.locator("#calendarDays .calendarDay.selected")).to_have_attribute("aria-label", target_label)
                        expect(page.locator("#calendarDays .selected")).to_be_focused()
                        page.locator(f'#calendarDays button[aria-label^="{test_day.isoformat()}"]').click()
                    assert page.locator("#calendarDays .calendarDay").count() >= 28
                    button.click()
                    expect(status).to_contain_text("AT mirror version checked · unchanged", timeout=165000)
                    state["version"] = 2
                    button.click()
                    expect(status).to_contain_text("AT mirror downloaded", timeout=165000)
                    expect(page.locator("#table")).to_contain_text("08:15")
                    expect(row).to_contain_text("Scheduled 08:15")
                    expect(row).to_contain_text("Delayed 5m")
                    expect(row).to_contain_text("08:20")
                    expect(row).to_contain_text("23:55 scheduled arrival")
                    state["down"] = True
                    button.click()
                    expect(status).to_contain_text("AT and mirror refresh unavailable", timeout=165000)
                    expect(page.locator("#table")).to_contain_text("08:15")
                    expect(button).to_be_enabled()
                    # A real double feed failure records only a bounded fixed code, never URLs.
                    diagnostic = page.evaluate("JSON.parse(localStorage.getItem('ferry-diagnostics-v1'))")
                    day = FIXTURE_NOW.astimezone(dt.timezone.utc).date().isoformat()
                    assert diagnostic[day]["gtfs-unavailable"]["count"] >= 1
                    assert "fixture-realtime" not in json.dumps(diagnostic)
                    assert "http://" not in json.dumps(diagnostic)
                    context.set_offline(True)
                    expect(status).to_contain_text("Live status unavailable offline")
                    button.click()
                    expect(status).to_contain_text("Offline · cached data", timeout=15000)
                    expect(page.locator("#table")).to_contain_text("08:15")
                    # Background timers may be suspended across midnight. Resume
                    # must reconcile the Auckland day before the next timer tick.
                    page.clock.set_fixed_time(FIXTURE_NOW + dt.timedelta(days=1))
                    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                    expect(page.locator("#tableDate")).to_have_attribute("datetime", "2027-02-04", timeout=2000)
                    expect(page.locator('[aria-label="2027-02-03"]')).to_be_disabled()
                    page.locator('[aria-label="2027-02-09"]').click()
                    page.clock.set_fixed_time(FIXTURE_NOW + dt.timedelta(days=2))
                    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                    expect(page.locator("#tableDate")).to_have_attribute("datetime", "2027-02-09")
                    expect(page.locator('[aria-label="2027-02-04"]')).to_be_disabled()
                    print(f"{engine}: CORS fallback, unchanged, changed feed, double failure, offline PASS")
                context.close()
                if not live:
                    # Reproduce the actual stale December snapshot before any
                    # network refresh. Both the day view and next departures
                    # must honor the dated, verified AT closures.
                    context = browser.new_context(**p.devices["iPhone 15"], service_workers="block")
                    stale_row = {"route": "HOBS", "direction": "city", "departure": "08:35", "arrival": "09:05"}
                    stale_other = {**stale_row, "route": "WSTH"}
                    stale = {"generated": "2026-12-09T00:00:00Z", "days": {
                        "2026-12-25": [stale_row, stale_other],
                        "2026-12-26": [stale_row, stale_other],
                    }}
                    context.add_init_script("localStorage.setItem('ferry-schedule-v3', " + json.dumps(json.dumps(stale)) + ")")
                    page = context.new_page()
                    page.clock.set_fixed_time(dt.datetime(2026, 12, 25, 7, 0, tzinfo=ZoneInfo("Pacific/Auckland")))
                    page.goto(app_url + "/")
                    expect(page.locator("#table .trip")).to_have_count(0)
                    expect(page.locator("#table .empty")).to_have_count(2)
                    expect(page.locator("#table")).to_contain_text("No service · Christmas Day")
                    expect(page.locator("#next .trip").first).to_contain_text("2026-12-26")
                    page.locator('#calendarDays button[aria-label^="2026-12-26"]').click()
                    expect(page.locator("#table .routehead").first).to_contain_text("West Harbour · 0 sailings")
                    expect(page.locator("#table")).to_contain_text("Hobsonville Point · 1 sailings")
                    context.close()
                    print(f"{engine}: stale Christmas closures PASS")
                    context = browser.new_context(**p.devices["iPhone 15"], service_workers="block")
                    stale = {"generated": "2026-12-31T00:00:00Z", "days": {
                        "2027-01-05": [stale_row, stale_other],
                        "2027-01-09": [stale_row, stale_other],
                    }}
                    context.add_init_script("localStorage.setItem('ferry-schedule-v3', " + json.dumps(json.dumps(stale)) + ")")
                    page = context.new_page()
                    page.clock.set_fixed_time(dt.datetime(2027, 1, 5, 7, 0, tzinfo=ZoneInfo("Pacific/Auckland")))
                    page.goto(app_url + "/")
                    expect(page.locator("#table .routehead").first).to_contain_text("West Harbour · 6 sailings")
                    expect(page.locator('#table .trip[aria-label="West Harbour"]').first).to_contain_text("07:40")
                    expect(page.locator("#dataStatus")).to_contain_text("Belaire reduced timetable")
                    expect(page.locator('#table .trip[aria-label="West Harbour"]').first).to_contain_text("Holiday timetable · live status unknown")
                    page.locator("#home").click()
                    expect(page.locator("#table .routehead").first).to_contain_text("West Harbour · 5 sailings")
                    expect(page.locator('#table .trip[aria-label="West Harbour"]').last).to_contain_text("17:25")
                    page.locator('#calendarDays button[aria-label^="2027-01-09"]').click()
                    expect(page.locator("#table .routehead").first).to_contain_text("West Harbour · 0 sailings")
                    context.close()
                    print(f"{engine}: reduced January schedule, source label and weekend closure PASS")
                if not live and engine == "chromium":
                    state.update(version=1, down=False)
                    context = browser.new_context(service_workers="allow")
                    page = context.new_page()
                    page.clock.set_fixed_time(FIXTURE_NOW)
                    page.goto(app_url + "/")
                    page.wait_for_function("!!navigator.serviceWorker.controller")
                    expect(page.locator("#table")).to_contain_text("07:00", timeout=165000)
                    page.evaluate("caches.open('unrelated-project-release')")
                    context.set_offline(True)
                    page.reload()
                    expect(page.locator("#table")).to_contain_text("07:00")
                    expect(page.locator("#dataStatus")).to_contain_text("Offline")
                    context.set_offline(False)
                    worker = root/"sw.js"
                    worker.write_text(worker.read_text().replace("ferry-dev-v11", "ferry-test-next"))
                    page.evaluate("navigator.serviceWorker.ready.then(r => r.update())")
                    expect(page.locator("#updatePopup")).to_be_visible(timeout=30000)
                    page.locator("#updateNow").click()
                    page.wait_for_function("navigator.serviceWorker.controller && !document.getElementById('updatePopup').open")
                    assert page.evaluate("caches.keys().then(keys => keys.includes('unrelated-project-release'))")
                    expect(page.locator("#table")).to_contain_text("07:00", timeout=165000)
                    context.close()
                    # A legacy installed page has a cached three-card shell and no update UI.
                    context = browser.new_context(service_workers="allow")
                    index = root/"index.html"
                    replacement = index.read_text()
                    legacy = """<body><div id="next"><div class="trip">1</div><div class="trip">2</div><div class="trip">3</div></div>
                    <script>localStorage.setItem('ferry-direction','home');navigator.serviceWorker.register('./sw.js');</script></body>"""
                    index.write_text(legacy)
                    worker.write_text("""self.addEventListener('install',e=>e.waitUntil(caches.open('ferry-express-v9').then(c=>c.addAll(['./','./index.html'])).then(()=>self.skipWaiting())));
                    self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
                    self.addEventListener('fetch',e=>{if(e.request.mode==='navigate')e.respondWith(caches.match('./'));});""")
                    page = context.new_page()
                    page.clock.set_fixed_time(FIXTURE_NOW)
                    page.goto(app_url + "/")
                    page.wait_for_function("!!navigator.serviceWorker.controller")
                    expect(page.locator("#next .trip")).to_have_count(3)
                    # Even an abandoned scoped cache must not prevent the one-time migration.
                    page.evaluate("caches.open('ferry-express:'+location.origin+'/:abandoned')")
                    index.write_text(replacement)
                    worker.write_text((SITE/"sw.js").read_text())
                    try:
                        page.evaluate("navigator.serviceWorker.ready.then(r=>r.update())")
                    except Exception as e:
                        if "Execution context was destroyed" not in str(e):
                            raise
                    expect(page.locator("#next .trip")).to_have_count(6,timeout=30000)
                    expect(page.locator("#home")).to_have_attribute("aria-pressed","true")
                    expect(page.locator("#updatePopup")).not_to_be_visible()
                    context.close()
                    print("chromium: offline reload, update popup, unrelated cache preservation PASS")
                browser.close()
        finally:
            app.shutdown()
            feed.shutdown()

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    for engine in (["chromium"] if args.live else ["chromium", "webkit"]):
        run(engine, args.live)
