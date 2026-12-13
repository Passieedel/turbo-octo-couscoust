import datetime as dt
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from dashboard import demo, web

TODAY = dt.date(2026, 12, 13)


class Client:
    def __init__(self, app):
        self.app, self.cookies = app, {}

    def req(self, method, path, data=None, headers=None, raw=None):
        body = raw if raw is not None else (urlencode(data).encode() if data else b"")
        path_info, _, query = path.partition("?")
        env = {"REQUEST_METHOD": method, "PATH_INFO": path_info, "QUERY_STRING": query,
               "wsgi.input": io.BytesIO(body), "CONTENT_LENGTH": str(len(body)),
               "wsgi.url_scheme": "https", "REMOTE_ADDR": "1.2.3.4",
               "HTTP_COOKIE": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        env.update(headers or {})
        out = {}
        text = b"".join(self.app(env, lambda s, h: out.update(status=s, headers=h))).decode()
        for k, v in out["headers"]:
            if k == "Set-Cookie":
                name, val = v.split(";")[0].split("=", 1)
                self.cookies[name] = val
        return out["status"], dict(out["headers"]), text

    def csrf(self, path="/"):
        return re.search(r"name='csrf' value='(\w+)'", self.req("GET", path)[2])[1]


def make_app(**kw):
    d = Path(tempfile.mkdtemp())
    return web.App(d / "t.db", secret="s", today=TODAY, **kw)


class Auth(unittest.TestCase):
    def setUp(self):
        self.app = make_app(password_hash=web.hash_password("correct horse battery", 1000), api_key="k")
        self.c = Client(self.app)

    def test_requires_login(self):
        status, headers, _ = self.c.req("GET", "/")
        self.assertTrue(status.startswith("303"))
        self.assertEqual(headers["Location"], "/login")
        self.assertIn("noindex", headers["X-Robots-Tag"])

    def test_login_and_rate_limit(self):
        for _ in range(5):
            self.assertIn("Onjuist", self.c.req("POST", "/login", {"wachtwoord": "fout"})[2])
        status, _, _ = self.c.req("POST", "/login", {"wachtwoord": "correct horse battery"})
        self.assertTrue(status.startswith("429"))

    def test_login_sets_secure_cookie(self):
        status, headers, _ = self.c.req("POST", "/login", {"wachtwoord": "correct horse battery"})
        self.assertTrue(status.startswith("303"))
        self.assertIn("Secure", headers["Set-Cookie"])
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertTrue(self.c.req("GET", "/")[0].startswith("200"))

    def test_tampered_cookie(self):
        self.c.cookies["sessie"] = "9999999999.deadbeef"
        self.assertTrue(self.c.req("GET", "/")[0].startswith("303"))

    def test_api_key(self):
        self.assertTrue(self.c.req("POST", "/api/import", raw=b"{}")[0].startswith("401"))
        payload = {"tasks": [{"project": "ownstack", "titel": "Via sync", "beschrijving": None, "blok": "B",
                              "status": "open", "deadline": None, "bron": "x.md", "bron_regel": 1,
                              "bron_sleutel": "abc", "eigenaar": "Pascal"},
                             {"project": "bestaat-niet", "titel": "x", "bron_sleutel": "zzz"}],
                   "applications": [], "activiteit": {"ownstack": "2026-12-12"}}
        status, _, text = self.c.req("POST", "/api/import", raw=json.dumps(payload).encode(),
                                     headers={"HTTP_AUTHORIZATION": "Bearer k"})
        self.assertTrue(status.startswith("200"), text)
        self.assertEqual(json.loads(text)["nieuwe_taken"], 1)


class Actions(unittest.TestCase):
    def setUp(self):
        self.app = make_app(require_login=False)
        self.c = Client(self.app)

    def test_all_pages_render(self):
        for path in ("/", "/projecten", "/project/ownstack", "/taken", "/taken?eigenaar=Claude",
                     "/sollicitaties", "/sollicitatie/nieuw", "/style.css", "/robots.txt"):
            self.assertTrue(self.c.req("GET", path)[0].startswith("200"), path)
        self.assertTrue(self.c.req("GET", "/project/bestaat-niet")[0].startswith("404"))

    def test_csrf_required(self):
        status, _, _ = self.c.req("POST", "/taak/nieuw", {"project": "ownstack", "titel": "x"})
        self.assertTrue(status.startswith("403"))

    def test_task_lifecycle_and_month_stats(self):
        tok = self.c.csrf("/project/ownstack")
        self.c.req("POST", "/taak/nieuw", {"csrf": tok, "project": "ownstack", "titel": "Testtaak",
                                           "deadline": "2026-12-20", "eigenaar": "Pascal",
                                           "terug": "/project/ownstack"})
        conn = self.app.conn()
        tid = conn.execute("SELECT id FROM tasks WHERE titel='Testtaak'").fetchone()[0]
        self.assertIn("Testtaak", self.c.req("GET", "/")[2])  # deadline within 14 days
        status, headers, _ = self.c.req("POST", f"/taak/{tid}/status",
                                        {"csrf": tok, "status": "klaar", "terug": "//evil.example"})
        self.assertEqual(headers["Location"], f"/?ongedaan={tid}-open")  # open redirect blocked, undo offered
        row = conn.execute("SELECT status, afgerond FROM tasks WHERE id=?", (tid,)).fetchone()
        self.assertEqual(row["status"], "klaar")
        self.assertIsNotNone(row["afgerond"])
        stats = self.app.month_stats(conn, dt.date.today())
        self.assertEqual((stats["afgerond"], stats["nieuw"]), (1, 1))

    def test_project_status_and_phase(self):
        tok = self.c.csrf("/projecten")
        self.c.req("POST", "/project/kanaallab/status", {"csrf": tok, "status": "gepauzeerd", "terug": "/projecten"})
        conn = self.app.conn()
        self.assertEqual(conn.execute("SELECT status FROM projects WHERE slug='kanaallab'").fetchone()[0],
                         "gepauzeerd")
        self.c.req("POST", "/sollicitatie/nieuw", {"csrf": tok, "werkgever": "Test BV", "fase": "te_doen",
                                                   "spoor": "overig"})
        aid = conn.execute("SELECT id FROM applications WHERE werkgever='Test BV'").fetchone()[0]
        self.c.req("POST", f"/sollicitatie/{aid}/fase", {"csrf": tok, "fase": "gesprek"})
        self.assertEqual(self.app.month_stats(conn, dt.date.today())["gesprekken"], 1)

    def test_escaping(self):
        tok = self.c.csrf("/project/ownstack")
        self.c.req("POST", "/taak/nieuw", {"csrf": tok, "project": "ownstack", "titel": "<script>x</script>"})
        text = self.c.req("GET", "/project/ownstack")[2]
        self.assertNotIn("<script>x", text)
        self.assertIn("&lt;script&gt;", text)


class Demo(unittest.TestCase):
    def test_build(self):
        out = Path(tempfile.mkdtemp())
        files = {f.name for f in demo.build(out, TODAY)}
        for name in ("index.html", "projecten.html", "sollicitaties.html", "project-ownstack.html",
                     "style.css", "demo.js"):
            self.assertIn(name, files)
        html = (out / "index.html").read_text()
        self.assertNotIn("href='/", html)
        self.assertNotIn("src='/", html)


if __name__ == "__main__":
    unittest.main()
