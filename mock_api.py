"""A fake Mevrik API that follows the Users Endpoint document. Used by --demo and the tests."""
import json
import random
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

KEY = "demo-key"
STATUSES = ["agent_present", "agent_online", "agent_break_request", "agent_on_hold",
            "agent_not_present", "agent_offline"]
WEIGHTS = [45, 8, 4, 14, 9, 20]
FIRST = "Ayesha Rafiq Nusrat Tanvir Farhana Imran Sadia Kamal Rumana Shakib Mitu Arif Jannat Sohel Lamia".split()
LAST = "Rahman Akter Hossain Chowdhury Islam Karim Begum Sarkar Haque Das".split()
GROUPS = ["Support", "Billing", "Escalations", "Sales", "Bangla desk"]
rng = random.Random(7)
lock = threading.Lock()


def person(uid, whatsapp):
    status = rng.choices(STATUSES, WEIGHTS)[0]
    if whatsapp and status == "agent_online":
        status = None
    first, last = rng.choice(FIRST), rng.choice(LAST)
    t = datetime.now(timezone.utc) - timedelta(minutes=rng.randint(1, 400))
    login = t - timedelta(minutes=rng.randint(5, 200))

    def stamp(d):
        if whatsapp:
            return d.strftime("%Y-%m-%dT%H:%M:%SZ")
        return (d + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S.%f")
    return {"id": uid, "user_workgroups": rng.sample(GROUPS, rng.randint(0 if whatsapp else 1, 2)),
            "username": "%s.%s%d" % (first.lower(), last.lower(), uid), "first_name": first, "last_name": last,
            "online_status": status, "last_assigned_at": stamp(t), "last_login_at": stamp(login),
            "current_tasks": rng.randint(0, 7) if status == "agent_present" else 0,
            "user_roles": ["supervisor" if rng.random() < .12 else "agent"],
            "_apps": rng.sample([1, 2, 3, 4, 17], rng.choice([1, 1, 2, 3]))}


PEOPLE = {"main": [person(300 + i, False) for i in range(58)],
          "whatsapp": [person(300 + i, True) for i in range(21)]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, data, message=None):
        body = {"success": code == 200, "data": data}
        if message:
            body["message"] = message
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        url = urlsplit(self.path)
        server = url.path.split("/")[1]
        if server not in PEOPLE or url.path.rstrip("/") != "/%s/core/agents" % server:
            return self.reply(404, [], "Not found")
        if self.headers.get("x-api-key") != KEY:
            return self.reply(401, [], "Invalid or missing API key")
        app = parse_qs(url.query).get("app_id", [""])[0]
        if server == "main" and app not in ("1", "2", "3", "4", "17"):
            return self.reply(400, [], {"app_id": ["This field is required."]})
        with lock:
            people = PEOPLE[server]
            for i in rng.sample(range(len(people)), 2):  # a little movement between fetches
                keep = people[i]
                people[i] = dict(person(keep["id"], server == "whatsapp"), _apps=keep["_apps"],
                                 username=keep["username"], first_name=keep["first_name"],
                                 last_name=keep["last_name"], user_workgroups=keep["user_workgroups"])
            rows = [{k: v for k, v in p.items() if k != "_apps"} for p in people
                    if server == "whatsapp" or int(app) in p["_apps"]]
        self.reply(200, rows)


def start():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return "http://127.0.0.1:%d" % server.server_port
