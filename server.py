#!/usr/bin/env python3
"""Mevrik active users dashboard. Standard library only.

    python3 server.py          real data, using config.json
    python3 server.py --demo   made-up data from a built-in fake API
"""
import argparse
import io
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent
DHAKA = timezone(timedelta(hours=6))
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
MAX_RESPONSE = 32 * 1024 * 1024
KEEP_RUNS = 500

# id -> (name, server, app_id). WhatsApp has its own server and takes no app_id.
APPS = {
    "live_chat": ("Live Chat", "main", 1),
    "social": ("Social Media", "main", 2),
    "chatbot": ("Chatbot", "main", 3),
    "email": ("Email", "main", 4),
    "signline": ("Signline", "main", 17),
    "whatsapp": ("WhatsApp", "whatsapp", None),
}
SERVER_NAMES = {"main": "Main server", "whatsapp": "WhatsApp server"}
KEY_ENV = {"main": "MEVRIK_MAIN_API_KEY", "whatsapp": "MEVRIK_WHATSAPP_API_KEY"}
DEFAULTS = {
    "port": 8765,
    "timeout_seconds": 20,
    "servers": {
        "main": {"base_url": "https://gpapi.mevrik.com:4203", "api_key": ""},
        "whatsapp": {"base_url": "https://gp-wa-mevrik-api.mevrik.com", "api_key": ""},
    },
    "apps": list(APPS),
    "schedule": {"mode": "off", "every_minutes": 15, "times": ["09:00"], "days": [0, 1, 2, 3, 4, 5, 6]},
}


class Invalid(ValueError):
    """A setting the user can correct. The message is shown in the dashboard."""


def now():
    return datetime.now(DHAKA)


# ---------- validation ----------

def check_url(value):
    value = str(value).strip().rstrip("/")
    try:
        parts = urllib.parse.urlsplit(value)
        parts.port
    except ValueError:
        raise Invalid("Server address is not a valid URL.")
    if not parts.hostname or parts.username or parts.query or parts.fragment:
        raise Invalid("Server address must look like https://example.com:4203.")
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):
        raise Invalid("Server address must start with https:// so the API key stays encrypted.")
    return value


def check_key(value):
    value = str(value).strip()
    if not re.fullmatch(r"[\x21-\x7e]*", value):
        raise Invalid("API key can't contain spaces, line breaks or non-English characters.")
    return value


def check_apps(value):
    if not isinstance(value, list) or not all(isinstance(a, str) and a in APPS for a in value):
        raise Invalid("Unknown app in the list.")
    if not value:
        raise Invalid("Choose at least one app.")
    return [a for a in APPS if a in value]


def check_schedule(value):
    if not isinstance(value, dict) or value.get("mode") not in ("off", "interval", "daily"):
        raise Invalid("Schedule must be off, interval or daily.")
    every = value.get("every_minutes")
    if type(every) is not int or not 1 <= every <= 1440:
        raise Invalid("Enter an interval from 1 to 1440 minutes.")
    times, days = value.get("times"), value.get("days")
    if not isinstance(times, list) or not all(
            isinstance(t, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t) for t in times):
        raise Invalid("Times must be written as HH:MM, for example 09:00.")
    if not isinstance(days, list) or not all(type(d) is int and 0 <= d <= 6 for d in days):
        raise Invalid("Days must be numbers from 0 (Monday) to 6 (Sunday).")
    if value["mode"] == "daily" and not (times and days):
        raise Invalid("Add at least one time and one day.")
    return {"mode": value["mode"], "every_minutes": every,
            "times": sorted(set(times)), "days": sorted(set(days))}


# ---------- config ----------

class Config:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        raw = json.loads(path.read_text()) if path.exists() else {}
        data = json.loads(json.dumps(DEFAULTS))
        data.update({k: raw[k] for k in ("port", "timeout_seconds", "apps") if k in raw})
        data["schedule"].update(raw.get("schedule", {}))
        for sid in SERVER_NAMES:
            data["servers"][sid].update(raw.get("servers", {}).get(sid, {}))
            data["servers"][sid]["base_url"] = check_url(data["servers"][sid]["base_url"])
            data["servers"][sid]["api_key"] = check_key(data["servers"][sid]["api_key"])
        data["apps"] = check_apps(data["apps"])
        data["schedule"] = check_schedule(data["schedule"])
        self.data = data
        self.save()

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f, indent=2)
            f.write("\n")
        os.replace(tmp, self.path)

    def key(self, sid):
        """Returns (key, came_from_environment)."""
        env = os.environ.get(KEY_ENV[sid], "")
        return (check_key(env), True) if env else (self.data["servers"][sid]["api_key"], False)

    def update_settings(self, body):
        with self.lock:
            servers = json.loads(json.dumps(self.data["servers"]))
            for sid, new in body.get("servers", {}).items():
                if sid not in servers:
                    raise Invalid("Unknown server.")
                if "base_url" in new:
                    servers[sid]["base_url"] = check_url(new["base_url"])
                if new.get("clear_key"):
                    servers[sid]["api_key"] = ""
                elif new.get("api_key"):  # blank means keep the saved key
                    servers[sid]["api_key"] = check_key(new["api_key"])
            apps = check_apps(body.get("apps", self.data["apps"]))
            self.data["servers"], self.data["apps"] = servers, apps
            self.save()

    def update_schedule(self, body):
        with self.lock:
            self.data["schedule"] = check_schedule(body)
            self.save()


# ---------- storage ----------

class Store:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        os.chmod(path, 0o600)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, trigger TEXT, started TEXT, finished TEXT, results TEXT);
            CREATE TABLE IF NOT EXISTS latest (app TEXT PRIMARY KEY, fetched TEXT, users TEXT);
        """)

    def save_run(self, trigger, started, finished, results):
        """Failed apps leave their previous good data in place."""
        summary = {a: {k: v for k, v in r.items() if k != "users"} for a, r in results.items()}
        with self.lock, self.db:
            self.db.execute("INSERT INTO runs (trigger, started, finished, results) VALUES (?,?,?,?)",
                            (trigger, started.isoformat(), finished.isoformat(), json.dumps(summary)))
            for app, r in results.items():
                if r["ok"]:
                    self.db.execute("REPLACE INTO latest VALUES (?,?,?)",
                                    (app, finished.isoformat(), json.dumps(r["users"])))
            self.db.execute("DELETE FROM runs WHERE id <= (SELECT MAX(id) FROM runs) - ?", (KEEP_RUNS,))

    def runs(self, limit=20):
        with self.lock:
            rows = self.db.execute(
                "SELECT id, trigger, started, finished, results FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r[0], "trigger": r[1], "started": r[2], "finished": r[3], "results": json.loads(r[4])}
                for r in rows]

    def last_scheduled(self):
        with self.lock:
            row = self.db.execute(
                "SELECT started FROM runs WHERE trigger='schedule' ORDER BY id DESC LIMIT 1").fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    def latest(self):
        with self.lock:
            rows = self.db.execute("SELECT app, fetched, users FROM latest").fetchall()
        return {r[0]: {"fetched": r[1], "users": json.loads(r[2])} for r in rows}


# ---------- Mevrik API ----------

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would forward the x-api-key header to wherever a redirect points."""
    def redirect_request(self, *args):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def api_message(raw):
    try:
        msg = json.loads(raw).get("message")
    except (ValueError, AttributeError):
        return ""
    if isinstance(msg, dict):
        return "; ".join("%s: %s" % (k, " ".join(map(str, v)) if isinstance(v, list) else v)
                         for k, v in msg.items())
    return str(msg or "")


def normalise_time(value, server):
    """Main server sends Bangladesh time with no offset; WhatsApp sends UTC with Z."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc if server == "whatsapp" else DHAKA)
    return parsed.astimezone(DHAKA).isoformat(timespec="seconds")


def clean_user(u, server):
    return {
        "id": u["id"],
        "username": u.get("username") or "",
        "name": " ".join(filter(None, (u.get("first_name"), u.get("last_name")))),
        "status": u.get("online_status"),
        "tasks": u.get("current_tasks") or 0,
        "workgroups": u.get("user_workgroups") or [],
        "roles": u.get("user_roles") or [],
        "assigned": normalise_time(u.get("last_assigned_at"), server),
        "login": normalise_time(u.get("last_login_at"), server),
    }


def fetch_app(app, base_url, key, timeout):
    _, server, app_id = APPS[app]
    began = time.monotonic()

    def fail(message, code=None):
        return {"ok": False, "error": message, "code": code, "ms": int((time.monotonic() - began) * 1000)}

    if not key:
        return fail("No API key saved for the %s." % SERVER_NAMES[server])
    url = base_url + "/core/agents" + ("?app_id=%d" % app_id if app_id else "")
    req = urllib.request.Request(url, headers={"x-api-key": key, "Accept": "application/json"})
    try:
        with OPENER.open(req, timeout=timeout) as res:
            raw = res.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            return fail("The response was too large.")
        body = json.loads(raw)
        if body.get("success") is not True or not isinstance(body.get("data"), list):
            return fail(api_message(raw) or "The server reported a failure without a reason.")
        users = [clean_user(u, server) for u in body["data"]]
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return fail("API key rejected. Check the key for the %s." % SERVER_NAMES[server], 401)
        if 300 <= e.code < 400:
            return fail("The server redirected the request. Check its address.", e.code)
        return fail("Server returned %d. %s" % (e.code, api_message(e.read(65536))), e.code)
    except urllib.error.URLError as e:
        return fail("Couldn't reach the server: %s" % e.reason)
    except OSError as e:
        return fail("Connection problem: %s" % (e or type(e).__name__))
    except (ValueError, KeyError, TypeError, AttributeError):
        return fail("The response wasn't in the expected format.")
    except Exception as e:  # keep details out: they could include request headers
        return fail("Unexpected error (%s)." % type(e).__name__)
    return {"ok": True, "count": len(users), "users": users, "ms": int((time.monotonic() - began) * 1000)}


# ---------- runs and schedule ----------

def next_time(schedule, after, last=None):
    """When the schedule fires next. `last` is the previous scheduled run."""
    if schedule["mode"] == "interval":
        step = timedelta(minutes=schedule["every_minutes"])
        return max(after, last + step) if last else after + step
    if schedule["mode"] == "daily":
        for offset in range(8):
            day = after.date() + timedelta(days=offset)
            if day.weekday() not in schedule["days"]:
                continue
            for t in schedule["times"]:
                hour, minute = map(int, t.split(":"))
                at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=DHAKA)
                if at > after:
                    return at
    return None


class Runner:
    def __init__(self, config, store):
        self.config, self.store = config, store
        self.busy = threading.Lock()
        self.wake = threading.Event()
        self.next_run = next_time(config.data["schedule"], now(), store.last_scheduled())
        threading.Thread(target=self.loop, daemon=True).start()

    def start(self, trigger):
        """Begin a run in the background. Returns False if one is already going."""
        if not self.busy.acquire(blocking=False):
            return False
        threading.Thread(target=self.run, args=(trigger,), daemon=True).start()
        return True

    def run(self, trigger):
        try:
            started = now()
            with self.config.lock:
                timeout = self.config.data["timeout_seconds"]
                jobs = [(a, self.config.data["servers"][APPS[a][1]]["base_url"], self.config.key(APPS[a][1])[0], timeout)
                        for a in self.config.data["apps"]]
            with ThreadPoolExecutor(len(jobs)) as pool:
                results = dict(zip([j[0] for j in jobs], pool.map(lambda j: fetch_app(*j), jobs)))
            self.store.save_run(trigger, started, now(), results)
            failed = [a for a, r in results.items() if not r["ok"]]
            print("%s  %s run: %d ok, %d failed" % (
                started.strftime("%Y-%m-%d %H:%M:%S"), trigger, len(results) - len(failed), len(failed)), flush=True)
        finally:
            self.busy.release()

    def reschedule(self):
        self.next_run = next_time(self.config.data["schedule"], now())
        self.wake.set()

    def loop(self):
        while True:
            due = self.next_run
            # Wake at least every 30s so a suspended laptop catches up promptly.
            wait = min(30, max(0, (due - now()).total_seconds())) if due else 30
            if self.wake.wait(wait):
                self.wake.clear()
                continue
            if due and due == self.next_run and now() >= due:
                self.next_run = next_time(self.config.data["schedule"], now())
                self.start("schedule")


# ---------- summary ----------

# Every status except agent_offline. Users with no status are not counted either.
ACTIVE_STATUSES = ("agent_online", "agent_present", "agent_break_request", "agent_on_hold", "agent_not_present")


def count_users(users):
    # Every status is listed, even at zero.
    statuses = dict.fromkeys(ACTIVE_STATUSES + ("agent_offline",), 0)
    for u in users:
        status = u.get("status")
        if status:
            statuses[status] = statuses.get(status, 0) + 1
    present = sum(u.get("status") == "agent_present" for u in users)
    on_break = sum(u.get("status") == "agent_on_hold" for u in users)
    return {"in_service": present, "on_break": on_break, "total": sum(u.get("status") in ACTIVE_STATUSES for u in users), "all_users": len(users), "statuses": statuses}


def summarise(enabled, latest, last_results):
    """User counts per app and overall. Apps with no data yet have null counts."""
    empty = dict.fromkeys(count_users([]))
    services, people = [], {}
    for app, (name, sid, _) in APPS.items():
        data = latest.get(app) if app in enabled else None
        result = last_results.get(app, {})
        services.append({"id": app, "name": name, "enabled": app in enabled,
                         "fetched": data["fetched"] if data else None, "error": result.get("error"),
                         **(count_users(data["users"]) if data else empty)})
        for u in data["users"] if data else []:
            # One person can be in several apps: count them once, using the newest data.
            key = (sid, u["id"])
            if key not in people or data["fetched"] > people[key][0]:
                people[key] = (data["fetched"], u)
    loaded = any(s["fetched"] for s in services)
    overall = count_users([u for _, u in people.values()]) if loaded else empty
    return {"services": services, "overall": overall}


# ---------- Excel export ----------

STATUS_NAMES = {
    "agent_present": "In service", "agent_online": "Logged in, not started",
    "agent_break_request": "Break requested", "agent_on_hold": "On break",
    "agent_not_present": "Stopped service", "agent_offline": "Logged out", None: "No status",
}
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
OOXML = "http://schemas.openxmlformats.org/"
XLSX_PARTS = {
    "[Content_Types].xml":
        '<Types xmlns="%(o)spackage/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="%(t)s.sheet.main+xml"/>'
        '%(overrides)s</Types>',
    "_rels/.rels":
        '<Relationships xmlns="%(o)spackage/2006/relationships"><Relationship Id="rId1" '
        'Type="%(o)sofficeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
    "xl/workbook.xml":
        '<workbook xmlns="%(o)sspreadsheetml/2006/main" xmlns:r="%(o)sofficeDocument/2006/relationships">'
        '<sheets>%(sheets)s</sheets></workbook>',
    "xl/_rels/workbook.xml.rels":
        '<Relationships xmlns="%(o)spackage/2006/relationships">%(rels)s</Relationships>',
}


def xlsx(sheets):
    """An Excel file from {sheet name: rows}. Text is stored as text, so nothing runs as a formula."""
    def cell(value):
        if type(value) is int:
            return "<c><v>%d</v></c>" % value
        text = re.sub(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", str(value))
        return '<c t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % escape(text)

    fill = {"o": OOXML, "t": "application/vnd.openxmlformats-officedocument.spreadsheetml",
            "overrides": "", "sheets": "", "rels": ""}
    pages = []
    for n, (name, rows) in enumerate(sheets.items(), 1):
        fill["overrides"] += ('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="%s.worksheet+xml"/>'
                              % (n, fill["t"]))
        fill["sheets"] += '<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(name), n, n)
        fill["rels"] += ('<Relationship Id="rId%d" Type="%sofficeDocument/2006/relationships/worksheet" '
                         'Target="worksheets/sheet%d.xml"/>' % (n, OOXML, n))
        pages.append('<worksheet xmlns="%sspreadsheetml/2006/main">'
                     '<cols><col min="1" max="%d" width="24" customWidth="1"/></cols><sheetData>%s</sheetData></worksheet>'
                     % (OOXML, len(rows[0]), "".join("<row>%s</row>" % "".join(map(cell, row)) for row in rows)))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, part in XLSX_PARTS.items():
            z.writestr(name, part % fill)
        for n, page in enumerate(pages, 1):
            z.writestr("xl/worksheets/sheet%d.xml" % n, page)
    return out.getvalue()


# "mervik" is accepted too, so the export works with either spelling.
EXPORT_PATHS = ("/api/v1/mevrik/active-user-export", "/api/v1/mervik/active-user-export")
SUMMARY_PATH = "/api/v1/mevrik/active-users"
# WhatsApp has its own server and no app_id number, so it is asked for by name.
EXPORT_IDS = {str(app_id or app): app for app, (_, _, app_id) in APPS.items()}


def export_app(query):
    """The app chosen by ?app_id= (or api_id=), or None for every app."""
    params = urllib.parse.parse_qs(query, keep_blank_values=True)
    values = params.pop("app_id", []) + params.pop("api_id", [])
    if params or len(values) > 1 or (values and values[0] not in EXPORT_IDS):
        raise Invalid("Use app_id with one of: %s." % ", ".join(EXPORT_IDS))
    return EXPORT_IDS[values[0]] if values else None


def user_rows(enabled, latest):
    """Active users only. A person in two apps is listed once for each."""
    rows = [("Username", "Status", "App")]
    for app, (name, _, _) in APPS.items():
        if app in enabled and app in latest:
            rows += [(u["username"], STATUS_NAMES.get(u["status"], u["status"]), name) for u in latest[app]["users"]
                     if u["status"] in ACTIVE_STATUSES]
    return rows


def summary_rows(apps, latest):
    """User counts by status for the chosen apps."""
    counts = summarise(apps, latest, {})
    rows = [("App", "app_id", *(STATUS_NAMES[s] for s in ACTIVE_STATUSES), "Total active")]
    ids = {app: app_id for app_id, app in EXPORT_IDS.items()}

    def row(name, app_id, c):
        if c["statuses"] is None:
            values = ["No data"] * (len(ACTIVE_STATUSES) + 1)
        else:
            values = [*(c["statuses"][s] for s in ACTIVE_STATUSES), c["total"]]
        return (name, app_id, *values)

    rows += [row(s["name"], ids[s["id"]], s) for s in counts["services"] if s["id"] in apps]
    if len(apps) > 1:
        rows.append(row("All apps (each person once)", "", counts["overall"]))
    return rows


# ---------- web server ----------

def make_handler(config, store, runner, demo):
    files = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
             "/style.css": ("style.css", "text/css")}

    def state():
        with config.lock:
            servers = []
            for sid, name in SERVER_NAMES.items():
                key, from_env = config.key(sid)
                servers.append({"id": sid, "name": name, "base_url": config.data["servers"][sid]["base_url"],
                                "has_key": bool(key), "key_from_env": from_env})
            return {
                "demo": demo, "servers": servers,
                "apps": [{"id": a, "name": v[0], "server": v[1], "enabled": a in config.data["apps"]}
                         for a, v in APPS.items()],
                "schedule": config.data["schedule"],
                "next_run": runner.next_run.isoformat() if runner.next_run else None,
                "running": runner.busy.locked(), "runs": store.runs(), "now": now().isoformat(),
            }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, body, kind="application/json", filename=None):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind if filename else kind + "; charset=utf-8")
            if filename:
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def local(self):
            """Blocks other websites from reaching this server through the browser."""
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            if urllib.parse.urlsplit("//" + host).hostname in LOOPBACK and origin in (None, "http://" + host):
                return True
            self.send(403, {"error": "Open the dashboard at http://localhost."})
            return False

        def do_GET(self):
            if not self.local():
                return
            path = self.path.split("?")[0]
            if path in files:
                name, kind = files[path]
                self.send(200, (ROOT / "static" / name).read_bytes(), kind)
            elif path == "/api/state":
                self.send(200, state())
            elif path == SUMMARY_PATH:
                try:
                    app = export_app(urllib.parse.urlsplit(self.path).query)
                except Invalid as e:
                    return self.send(400, {"error": str(e)})
                runs = store.runs(1)
                out = summarise(config.data["apps"], store.latest(), runs[0]["results"] if runs else {})
                if app:  # one app: its row, and the same counts as the overall
                    row = next(s for s in out["services"] if s["id"] == app)
                    out = {"services": [row], "overall": {k: row[k] for k in out["overall"]}}
                self.send(200, out)
            elif path in EXPORT_PATHS:
                try:
                    app = export_app(urllib.parse.urlsplit(self.path).query)
                except Invalid as e:
                    return self.send(400, {"error": str(e)})
                latest = store.latest()
                apps = config.data["apps"] if app is None else [a for a in config.data["apps"] if a == app]
                # An error is clearer than an empty sheet that looks like nobody is working.
                if not any(a in latest for a in apps):
                    return self.send(404, {"error": "No data for this app. Turn it on and fetch first."})
                name = "mevrik-users%s.xlsx" % ("-" + app if app else "")
                self.send(200, xlsx({"Users": user_rows(apps, latest), "Summary": summary_rows(apps, latest)}), XLSX_TYPE, name)
            elif path == "/api/users":
                self.send(200, store.latest())
            else:
                self.send(404, {"error": "Not found."})

        def do_POST(self):
            if not self.local():
                return
            if self.headers.get_content_type() != "application/json":
                return self.send(415, {"error": "Send JSON."})
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 <= size <= 65536:
                    raise Invalid("Request is too large.")
                body = json.loads(self.rfile.read(size) or b"{}")
                if self.path == "/api/run":
                    if not runner.start("manual"):
                        return self.send(409, {"error": "A fetch is already running."})
                elif self.path == "/api/settings":
                    config.update_settings(body)
                elif self.path == "/api/schedule":
                    config.update_schedule(body)
                    runner.reschedule()
                else:
                    return self.send(404, {"error": "Not found."})
                self.send(200, state())
            except Invalid as e:
                self.send(400, {"error": str(e)})
            except (ValueError, TypeError, AttributeError):
                self.send(400, {"error": "The request wasn't in the expected format."})

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--demo", action="store_true", help="use made-up data instead of the Mevrik API")
    parser.add_argument("--port", type=int, help="override the port in config.json")
    args = parser.parse_args()

    data_dir = ROOT / ("data-demo" if args.demo else "data")
    data_dir.mkdir(mode=0o700, exist_ok=True)
    try:
        config = Config(data_dir / "config.json" if args.demo else ROOT / "config.json")
    except ValueError as e:
        raise SystemExit("config.json has a problem: %s" % e)
    if args.demo:
        import mock_api
        for name in KEY_ENV.values():  # never send a real key anywhere in demo mode
            os.environ.pop(name, None)
        url = mock_api.start()
        for sid in SERVER_NAMES:
            config.data["servers"][sid] = {"base_url": url + "/" + sid, "api_key": mock_api.KEY}

    store = Store(data_dir / "dashboard.db")
    port = args.port or config.data["port"]
    # Bind before starting the scheduler, so a second copy exits instead of fetching twice.
    server = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    server.RequestHandlerClass = make_handler(config, store, Runner(config, store), args.demo)
    print("Dashboard: http://localhost:%d%s" % (port, "  (demo data)" if args.demo else ""), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
