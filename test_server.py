"""Run with: python3 -m unittest"""
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.etree import ElementTree

import mock_api
import server
from server import DHAKA


class FetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = mock_api.start()

    def test_every_app_loads(self):
        for app, (_, sid, _) in server.APPS.items():
            r = server.fetch_app(app, "%s/%s" % (self.url, sid), mock_api.KEY, 5)
            self.assertTrue(r["ok"], r)
            self.assertGreater(r["count"], 0)

    def test_wrong_key_and_missing_key(self):
        r = server.fetch_app("email", self.url + "/main", "wrong", 5)
        self.assertEqual((r["ok"], r["code"]), (False, 401))
        self.assertIn("No API key", server.fetch_app("email", self.url + "/main", "", 5)["error"])

    def test_field_errors_are_readable(self):
        self.assertEqual(server.api_message(b'{"message":{"app_id":["This field is required."]}}'),
                         "app_id: This field is required.")

    def test_key_does_not_follow_redirects(self):
        seen = []

        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/stolen")
                self.end_headers()

            def log_message(self, *a):
                pass
        s = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        r = server.fetch_app("email", "http://127.0.0.1:%d" % s.server_port, "k", 5)
        s.shutdown()
        s.server_close()
        self.assertFalse(r["ok"])
        self.assertEqual(seen, ["/core/agents?app_id=4"])

    def test_times_from_both_servers_agree(self):
        self.assertEqual(server.normalise_time("2026-12-29T10:15:00.123456", "main"),
                         server.normalise_time("2026-12-29T04:15:00Z", "whatsapp"))


class SummaryTests(unittest.TestCase):
    def test_counts(self):
        def data(*users):
            return {"fetched": "2026-12-29T10:00:00+06:00", "users": [{"id": i, "status": s} for i, s in users]}
        latest = {"email": data((1, "agent_present"), (2, "agent_on_hold")),
                  "social": data((1, "agent_present"), (3, "agent_not_present"))}
        out = server.summarise(list(server.APPS), latest, {})
        statuses = out["overall"].pop("statuses")
        self.assertEqual(out["overall"], {"in_service": 1, "on_break": 1, "total": 2})
        self.assertEqual(sorted(statuses), sorted(server.ACTIVE_STATUSES))
        self.assertEqual(len(out["services"]), 6)
        statuses = server.ACTIVE_STATUSES + ("agent_break_request", "agent_not_present", "agent_offline", None)
        self.assertEqual(server.count_users([{"status": s} for s in statuses])["total"], 3)
        self.assertIsNone(out["services"][0]["total"])


class ExcelTests(unittest.TestCase):
    def test_export(self):
        latest = {"email": {"users": [{"username": "=a<&\x01", "status": "agent_on_hold"}]}}
        rows = server.user_rows(["email"], latest)
        self.assertEqual(rows[1], ("=a<&\x01", "On break", "Email"))
        with zipfile.ZipFile(io.BytesIO(server.xlsx({"Users": rows}))) as z:
            for name in z.namelist():
                ElementTree.fromstring(z.read(name))
            self.assertIn(b">=a&lt;&amp;</t>", z.read("xl/worksheets/sheet1.xml"))

    def test_logged_out_left_out_and_app_choice(self):
        users = [{"username": s, "status": s} for s in ("agent_present", "agent_on_hold", "agent_offline", None)]
        rows = server.user_rows(["email"], {"email": {"users": users}})
        self.assertEqual([r[0] for r in rows[1:]], ["agent_present", "agent_on_hold"])
        latest = {"email": {"fetched": "t", "users": [dict(u, id=i) for i, u in enumerate(users)]}}
        self.assertEqual(server.summary_rows(["email"], latest)[1:], [("Email", "4", 0, 1, 1, 2)])
        self.assertEqual(server.export_app("app_id=17"), "signline")
        self.assertEqual(server.export_app("api_id=1"), "live_chat")
        self.assertIsNone(server.export_app(""))
        for bad in ("app_id=9", "app_id=", "appid=1", "app_id=1&app_id=2"):
            with self.assertRaises(server.Invalid):
                server.export_app(bad)


class ScheduleTests(unittest.TestCase):
    tue = datetime(2026, 12, 29, 10, 0, tzinfo=DHAKA)

    def test_interval(self):
        s = {"mode": "interval", "every_minutes": 15}
        self.assertEqual(server.next_time(s, self.tue), self.tue + timedelta(minutes=15))
        self.assertEqual(server.next_time(s, self.tue, self.tue - timedelta(minutes=5)), self.tue + timedelta(minutes=10))
        self.assertEqual(server.next_time(s, self.tue, self.tue - timedelta(days=1)), self.tue)

    def test_daily(self):
        s = {"mode": "daily", "times": ["09:00", "17:30"], "days": [1]}
        self.assertEqual(server.next_time(s, self.tue), self.tue.replace(hour=17, minute=30))
        s["times"] = ["09:00"]
        self.assertEqual(server.next_time(s, self.tue), self.tue.replace(hour=9) + timedelta(days=7))


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_failed_fetch_keeps_old_data(self):
        store = server.Store(self.dir / "t.db")
        t = server.now()
        store.save_run("manual", t, t, {"email": {"ok": True, "users": [{"id": 1, "status": "agent_present"}, {"id": 2, "status": "agent_offline"}], "count": 2, "ms": 1}})
        store.save_run("schedule", t, t, {"email": {"ok": False, "error": "x", "ms": 1}})
        self.assertEqual(store.latest()["email"]["users"], [{"id": 1, "status": "agent_present"}])
        self.assertFalse(store.runs()[0]["results"]["email"]["ok"])
        store.db.close()

    def test_config_is_private_and_validated(self):
        path = self.dir / "config.json"
        c = server.Config(path)
        c.update_settings({"servers": {"main": {"api_key": "abc"}}})
        c.update_settings({"servers": {"main": {"api_key": ""}}})
        self.assertEqual(json.loads(path.read_text())["servers"]["main"]["api_key"], "abc")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        for bad in ({"servers": {"main": {"base_url": "http://example.com"}}},
                    {"servers": {"main": {"api_key": "a\nb"}}}, {"apps": []}):
            with self.assertRaises(server.Invalid):
                c.update_settings(bad)


if __name__ == "__main__":
    unittest.main()
