"""The dashboard web app: a dependency-free WSGI application.

Runs locally (py -m dashboard server) and on DirectAdmin/CloudLinux "Setup Python App"
(Passenger, see passenger_wsgi.py). Mobile-first; works without JavaScript.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import time
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, quote

from . import db, importer, seed

TASK_STATUS = ["open", "bezig", "wacht", "klaar", "geschrapt"]
OPEN_STATUS = ("open", "bezig", "wacht")
PROJECT_STATUS = ["focus", "actief", "gepauzeerd", "idee", "archief"]
PHASES = ["te_doen", "verstuurd", "reactie", "gesprek", "aanbod", "afgewezen", "vervallen"]
PHASE_LABEL = {"te_doen": "Te doen", "verstuurd": "Verstuurd", "reactie": "Reactie",
               "gesprek": "Gesprek", "aanbod": "Aanbod", "afgewezen": "Afgewezen",
               "vervallen": "Vervallen"}
TRACKS = ["marketing/SEA", "techniek/handwerk", "overig"]
MONTHS_NL = ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
             "september", "oktober", "november", "december"]
SESSION_DAYS = 30
MAX_BODY = 5 * 1024 * 1024

STATIC = Path(__file__).parent / "static"


def e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def nl_date(iso: str | None, today: dt.date | None = None) -> str:
    if not iso:
        return ""
    try:
        d = dt.date.fromisoformat(iso[:10])
    except ValueError:
        return iso
    s = f"{d.day} {MONTHS_NL[d.month - 1][:3]}"
    if today and d.year != today.year:
        s += f" {d.year}"
    return s


# ---------------------------------------------------------------- passwords

def hash_password(password: str, iterations: int = 600_000) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, it, salt, dk = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(it))
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------- request

class Request:
    def __init__(self, environ):
        self.environ = environ
        self.method = environ.get("REQUEST_METHOD", "GET").upper()
        self.path = environ.get("PATH_INFO", "/") or "/"
        self.query = {k: v[-1] for k, v in parse_qs(environ.get("QUERY_STRING", "")).items()}
        self.cookies = {k: m.value for k, m in SimpleCookie(environ.get("HTTP_COOKIE", "")).items()}
        self._body = None

    @property
    def body(self) -> bytes:
        if self._body is None:
            try:
                n = int(self.environ.get("CONTENT_LENGTH") or 0)
            except ValueError:
                n = 0
            self._body = self.environ["wsgi.input"].read(min(n, MAX_BODY)) if n > 0 else b""
        return self._body

    @property
    def form(self) -> dict:
        return {k: v[-1] for k, v in parse_qs(self.body.decode("utf-8", "replace"),
                                              keep_blank_values=True).items()}

    @property
    def https(self) -> bool:
        return (self.environ.get("wsgi.url_scheme") == "https"
                or self.environ.get("HTTPS", "").lower() in ("on", "1")
                or self.environ.get("HTTP_X_FORWARDED_PROTO") == "https")


class Response:
    def __init__(self, body: str | bytes = "", status: str = "200 OK",
                 ctype: str = "text/html; charset=utf-8", headers: list | None = None):
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status
        self.headers = [("Content-Type", ctype)] + (headers or [])


def redirect(location: str) -> Response:
    return Response("", "303 See Other", headers=[("Location", location)])


def safe_back(value: str | None, default: str = "/") -> str:
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return default


# ---------------------------------------------------------------- app

class App:
    def __init__(self, db_path: Path | str, *, secret: str | None = None,
                 password_hash: str | None = None, api_key: str | None = None,
                 require_login: bool = True, vault_name: str = "Obsidian Vault",
                 today=None):
        self.db_path = Path(db_path)
        self.secret = (secret or secrets.token_hex(32)).encode()
        self.password_hash = password_hash
        self.api_key = api_key
        self.require_login = require_login
        self.vault_name = vault_name
        self._today = today
        conn = self.conn()
        db.init(conn)
        seed.seed_projects(conn)
        conn.close()

    # -- helpers
    def today(self) -> dt.date:
        return self._today() if callable(self._today) else (self._today or dt.date.today())

    def conn(self) -> sqlite3.Connection:
        return db.connect(self.db_path)

    def sign(self, payload: str) -> str:
        return hmac.new(self.secret, payload.encode(), hashlib.sha256).hexdigest()

    def session_ok(self, req: Request) -> bool:
        if not self.require_login:
            return True
        raw = req.cookies.get("sessie", "")
        if "." not in raw:
            return False
        payload, sig = raw.rsplit(".", 1)
        if not hmac.compare_digest(self.sign(payload), sig):
            return False
        try:
            return int(payload) > time.time()
        except ValueError:
            return False

    def csrf(self, req: Request) -> str:
        return self.sign("csrf:" + req.cookies.get("sessie", "anon"))[:32]

    def obsidian(self, note: str) -> str:
        return f"obsidian://open?vault={quote(self.vault_name)}&file={quote(note.removesuffix('.md'))}"

    # -- WSGI
    def __call__(self, environ, start_response):
        req = Request(environ)
        try:
            resp = self.dispatch(req)
        except Exception:  # noqa: BLE001 - never leak a traceback to the browser
            import traceback
            traceback.print_exc()
            resp = Response(self.page(req, "Fout", "<div class='empty'>Er ging iets mis. "
                                                    "Zie het serverlog.</div>"), "500 Internal Server Error")
        headers = resp.headers + [
            ("X-Frame-Options", "DENY"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("X-Robots-Tag", "noindex, nofollow"),
            ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                                        "frame-ancestors 'none'; form-action 'self'; base-uri 'none'"),
        ]
        if not any(h[0] == "Cache-Control" for h in headers):
            headers.append(("Cache-Control", "no-store"))
        start_response(resp.status, headers)
        return [resp.body]

    def dispatch(self, req: Request) -> Response:
        p = req.path.rstrip("/") or "/"
        if p in ("/style.css", "/app.js", "/icon.svg"):
            ctype = {"css": "text/css", "js": "application/javascript", "svg": "image/svg+xml"}[p.rsplit(".", 1)[1]]
            return Response((STATIC / p[1:]).read_bytes(), ctype=ctype + "; charset=utf-8",
                            headers=[("Cache-Control", "public, max-age=3600")])
        if p == "/robots.txt":
            return Response("User-agent: *\nDisallow: /\n", ctype="text/plain")
        if p == "/manifest.webmanifest":
            return Response(json.dumps({"name": "Projectdashboard", "short_name": "Dashboard",
                                        "start_url": "/", "display": "standalone",
                                        "background_color": "#0b0d10", "theme_color": "#0b0d10",
                                        "icons": [{"src": "/icon.svg", "sizes": "any",
                                                   "type": "image/svg+xml"}]}),
                            ctype="application/manifest+json")
        if p.startswith("/api/"):
            return self.api(req, p)
        if p == "/login":
            return self.login(req)
        if not self.session_ok(req):
            return redirect("/login")
        if req.method == "POST":
            if not hmac.compare_digest(req.form.get("csrf", ""), self.csrf(req)):
                return Response("Formulier verlopen, ververs de pagina.", "403 Forbidden",
                                ctype="text/plain; charset=utf-8")
            return self.post(req, p)
        parts = p.strip("/").split("/")
        if p == "/":
            return Response(self.view_today(req))
        if p == "/projecten":
            return Response(self.view_projects(req))
        if parts[0] == "project" and len(parts) == 2:
            return self.view_project(req, parts[1])
        if parts[0] == "taak" and len(parts) == 2 and parts[1].isdigit():
            return self.view_task(req, int(parts[1]))
        if p == "/taken":
            return Response(self.view_tasks(req))
        if p == "/sollicitaties":
            return Response(self.view_applications(req))
        if parts[0] == "sollicitatie" and len(parts) == 2 and (parts[1].isdigit() or parts[1] == "nieuw"):
            return self.view_application(req, parts[1])
        return Response(self.page(req, "Niet gevonden", "<div class='empty'>Deze pagina bestaat niet.</div>"),
                        "404 Not Found")

    # ------------------------------------------------------------ layout
    NAV = [("/", "Vandaag", "vandaag"), ("/projecten", "Projecten", "projecten"),
           ("/taken", "Taken", "taken"), ("/sollicitaties", "Sollicitaties", "sollicitaties")]
    NAV_ICONS = {
        "vandaag": "<path d='M4 6h16M4 12h16M4 18h10'/>",
        "projecten": "<rect x='3' y='3' width='8' height='8' rx='2'/><rect x='13' y='3' width='8' height='8' rx='2'/>"
                     "<rect x='3' y='13' width='8' height='8' rx='2'/><rect x='13' y='13' width='8' height='8' rx='2'/>",
        "taken": "<path d='M4 7l3 3 5-6M4 17l3 3 5-6M15 8h6M15 18h6'/>",
        "sollicitaties": "<rect x='3' y='4' width='5' height='16' rx='1.5'/><rect x='10' y='4' width='5' height='10' rx='1.5'/>"
                         "<rect x='17' y='4' width='4' height='13' rx='1.5'/>",
    }

    def page(self, req: Request, title: str, body: str, active: str = "") -> str:
        nav = "".join(
            f"<a href='{href}' class='{'on' if key == active else ''}'>"
            f"<svg viewBox='0 0 24 24' aria-hidden='true'>{self.NAV_ICONS[key]}</svg><span>{label}</span></a>"
            for href, label, key in self.NAV)
        logout = ""
        if self.require_login:
            logout = (f"<form method='post' action='/logout' class='logout'>{self.csrf_field(req)}"
                      f"<button class='link'>Uitloggen</button></form>")
        return (f"<!DOCTYPE html><html lang='nl'><head><meta charset='utf-8'>"
                f"<meta name='viewport' content='width=device-width,initial-scale=1,viewport-fit=cover'>"
                f"<meta name='theme-color' content='#0b0d10'><meta name='robots' content='noindex'>"
                f"<link rel='manifest' href='/manifest.webmanifest'><link rel='icon' href='/icon.svg'>"
                f"<link rel='apple-touch-icon' href='/icon.svg'>"
                f"<title>{e(title)} · Dashboard</title><link rel='stylesheet' href='/style.css'>"
                f"<script src='/app.js' defer></script></head><body>"
                f"<header class='top'><a class='brand' href='/'>Dashboard</a><nav class='nav'>{nav}</nav>"
                f"{logout}</header><main>{body}</main></body></html>")

    def csrf_field(self, req: Request) -> str:
        return f"<input type='hidden' name='csrf' value='{self.csrf(req)}'>"

    def status_form(self, req: Request, action: str, name: str, options, current, back: str,
                    labels: dict | None = None, cls: str = "") -> str:
        opts = "".join(f"<option value='{e(o)}'{' selected' if o == current else ''}>"
                       f"{e((labels or {}).get(o, o))}</option>" for o in options)
        return (f"<form method='post' action='{e(action)}' class='inline {cls}'>{self.csrf_field(req)}"
                f"<input type='hidden' name='terug' value='{e(back)}'>"
                f"<select name='{name}' data-auto aria-label='{name}'>{opts}</select>"
                f"<button class='btn small autobtn'>OK</button></form>")

    def task_row(self, req: Request, t, back: str, show_project: bool = False) -> str:
        today = self.today()
        done = t["status"] in ("klaar", "geschrapt")
        meta = []
        if show_project:
            meta.append(f"<span class='tag proj'>{e(t['projectnaam'])}</span>")
        if t["deadline"]:
            late = not done and t["deadline"] < today.isoformat()
            soon = not done and t["deadline"] <= (today + dt.timedelta(days=7)).isoformat()
            meta.append(f"<span class='tag {'late' if late else 'soon' if soon else ''}'>"
                        f"{'te laat · ' if late else ''}{nl_date(t['deadline'], today)}</span>")
        if t["status"] in ("bezig", "wacht"):
            meta.append(f"<span class='tag acc'>{t['status']}</span>")
        if t["eigenaar"] == "Claude":
            meta.append("<span class='tag claude'>Claude</span>")
        new_status = "open" if done else "klaar"
        check = (f"<form method='post' action='/taak/{t['id']}/status' class='check'>{self.csrf_field(req)}"
                 f"<input type='hidden' name='status' value='{new_status}'>"
                 f"<input type='hidden' name='terug' value='{e(back)}'>"
                 f"<button class='tick {'done' if done else ''}' aria-label="
                 f"'{'Heropenen' if done else 'Afvinken'}'></button></form>")
        return (f"<li class='task {'is-done' if done else ''}'>{check}"
                f"<a class='body' href='/taak/{t['id']}?terug={quote(back)}'>"
                f"<span class='title'>{e(t['titel'])}</span>"
                f"<span class='meta'>{''.join(meta)}</span></a></li>")

    # ------------------------------------------------------------ views
    def month_stats(self, c: sqlite3.Connection, today: dt.date) -> dict:
        start = today.replace(day=1).isoformat()
        end = (today.replace(day=28) + dt.timedelta(days=4)).replace(day=1).isoformat()
        q = lambda sql, *a: c.execute(sql, a).fetchone()[0]  # noqa: E731
        metric = lambda key: c.execute(  # noqa: E731
            "SELECT SUM(waarde), COUNT(*) FROM metrics WHERE sleutel=? AND datum>=? AND datum<?",
            (key, start, end)).fetchone()
        return {
            "afgerond": q("SELECT COUNT(*) FROM tasks WHERE status='klaar' AND afgerond>=? AND afgerond<?",
                          start, end),
            "nieuw": q("SELECT COUNT(*) FROM tasks WHERE bron IN ('dashboard','inbox') "
                       "AND aangemaakt>=? AND aangemaakt<?", start, end),
            "gesprekken": q("SELECT COUNT(*) FROM events WHERE soort='application_phase' "
                            "AND json_extract(details,'$.naar')='gesprek' AND tijd>=? AND tijd<?", start, end),
            "omzet": metric("omzet"),
            "bezoekers": metric("bezoekers"),
        }

    def view_today(self, req: Request) -> str:
        c = self.conn()
        today = self.today()
        s = self.month_stats(c, today)

        def tile(value, label, sub=""):
            return (f"<div class='tile'><div class='n'>{value}</div><div class='l'>{label}</div>"
                    f"{f'<div class=s>{sub}</div>' if sub else ''}</div>")

        omzet = f"€ {s['omzet'][0]:,.0f}".replace(",", ".") if s["omzet"][1] else "—"
        bezoekers = f"{s['bezoekers'][0]:,.0f}".replace(",", ".") if s["bezoekers"][1] else "—"
        tiles = (tile(s["afgerond"], "taken afgerond", f"{s['nieuw']} nieuw erbij")
                 + tile(s["gesprekken"], "sollicitatiegesprekken")
                 + tile(omzet, "omzet eigen projecten", "" if s["omzet"][1] else "niet gekoppeld")
                 + tile(bezoekers, "bezoekers", "" if s["bezoekers"][1] else "niet gekoppeld"))

        horizon = (today + dt.timedelta(days=14)).isoformat()
        rows = c.execute(
            "SELECT t.*, p.slug, p.naam projectnaam FROM tasks t JOIN projects p ON p.id=t.project_id "
            "WHERE t.status IN ('open','bezig','wacht') AND t.deadline IS NOT NULL AND t.deadline<=? "
            "ORDER BY t.deadline, p.volgorde", (horizon,)).fetchall()
        apps = c.execute(
            "SELECT * FROM applications WHERE sluitingsdatum IS NOT NULL AND sluitingsdatum<=? "
            "AND sluitingsdatum>=? AND fase='te_doen' ORDER BY sluitingsdatum",
            (horizon, today.isoformat())).fetchall()
        milestones = c.execute(
            "SELECT * FROM projects WHERE mijlpaal_datum BETWEEN ? AND ? AND status IN ('focus','actief') "
            "ORDER BY mijlpaal_datum", (today.isoformat(), horizon)).fetchall()
        deadlines = "".join(self.task_row(req, t, "/", show_project=True) for t in rows)
        extra = "".join(
            f"<li class='task'><span class='check'><span class='dot'></span></span>"
            f"<a class='body' href='/sollicitatie/{a['id']}'><span class='title'>Sollicitatie "
            f"{e(a['werkgever'])} sluit</span><span class='meta'><span class='tag soon'>"
            f"{nl_date(a['sluitingsdatum'], today)}</span><span class='tag'>sollicitatie</span></span></a></li>"
            for a in apps)
        extra += "".join(
            f"<li class='task'><span class='check'><span class='dot acc'></span></span>"
            f"<a class='body' href='/project/{e(p['slug'])}'><span class='title'>{e(p['mijlpaal'])}</span>"
            f"<span class='meta'><span class='tag soon'>{nl_date(p['mijlpaal_datum'], today)}</span>"
            f"<span class='tag'>{e(p['naam'])} · mijlpaal</span></span></a></li>" for p in milestones)

        mine = c.execute(
            "SELECT t.*, p.slug, p.naam projectnaam FROM tasks t JOIN projects p ON p.id=t.project_id "
            "WHERE t.status IN ('open','bezig','wacht') AND t.eigenaar='Pascal' AND p.status='focus' "
            "ORDER BY t.status='bezig' DESC, t.deadline IS NULL, t.deadline, "
            "COALESCE(t.prioriteit,2), p.volgorde, t.id LIMIT 12").fetchall()
        total_mine = c.execute(
            "SELECT COUNT(*) FROM tasks t JOIN projects p ON p.id=t.project_id "
            "WHERE t.status IN ('open','bezig','wacht') AND t.eigenaar='Pascal' AND p.status='focus'"
        ).fetchone()[0]
        claude_n = c.execute("SELECT COUNT(*) FROM tasks WHERE eigenaar='Claude' "
                             "AND status IN ('open','bezig','wacht')").fetchone()[0]
        c.close()
        month = MONTHS_NL[today.month - 1]
        body = (f"<h1>Vandaag <small>{today.day} {MONTHS_NL[today.month - 1]}</small></h1>"
                f"<h2 class='sec'>Focus {month}</h2><div class='tiles'>{tiles}</div>"
                f"<h2 class='sec'>Deadlines komende 14 dagen</h2>"
                + (f"<ul class='tasks'>{deadlines}{extra}</ul>" if deadlines or extra
                   else "<div class='empty'>Geen deadlines in de komende 14 dagen.</div>")
                + f"<h2 class='sec'>Voor jou <small>{total_mine} open in focusprojecten</small></h2>"
                + (f"<ul class='tasks'>{''.join(self.task_row(req, t, '/', True) for t in mine)}</ul>"
                   if mine else "<div class='empty'>Niets open in je focusprojecten.</div>")
                + f"<p class='more'><a href='/taken?eigenaar=Pascal'>Alle taken van jou →</a>"
                  f"{f' · <a href=/taken?eigenaar=Claude>{claude_n} taken voor Claude →</a>' if claude_n else ''}</p>")
        return self.page(req, "Vandaag", body, "vandaag")

    def project_rows(self, c):
        return c.execute(
            "SELECT p.*, "
            "COALESCE(SUM(t.status IN ('open','bezig','wacht')),0) open_n, "
            "COALESCE(SUM(t.status='klaar'),0) klaar_n, "
            "MIN(CASE WHEN t.status IN ('open','bezig','wacht') THEN t.deadline END) volgende "
            "FROM projects p LEFT JOIN tasks t ON t.project_id=p.id GROUP BY p.id "
            "ORDER BY p.volgorde, p.naam").fetchall()

    def project_card(self, req: Request, p, names: dict) -> str:
        today = self.today()
        total = p["open_n"] + p["klaar_n"]
        bar = f"<progress max='{total}' value='{p['klaar_n']}'></progress>" if total else ""
        facts = []
        if total:
            facts.append(f"<b>{p['open_n']}</b> open · {p['klaar_n']} klaar")
        if p["volgende"]:
            late = p["volgende"] < today.isoformat()
            facts.append(f"<span class='{'late' if late else ''}'>volgende deadline "
                         f"{nl_date(p['volgende'], today)}</span>")
        if p["laatste_activiteit"]:
            facts.append(f"actief {nl_date(p['laatste_activiteit'], today)}")
        parent = f"<span class='tag'>onder {e(names.get(p['ouder_slug']))}</span>" if p["ouder_slug"] else ""
        status = self.status_form(req, "/project/%s/status" % p["slug"], "status", PROJECT_STATUS,
                                  p["status"], "/projecten", cls="pill")
        mijlpaal = "<p class='mijlpaal'>%s</p>" % e(p["mijlpaal"]) if p["mijlpaal"] else ""
        return (f"<article class='card status-{p['status']}'>"
                f"<div class='card-head'><a href='/project/{e(p['slug'])}' class='pname'>{e(p['naam'])}</a>"
                f"{status}</div>{parent}{mijlpaal}"
                f"{bar}<p class='facts'>{' · '.join(facts)}</p></article>")

    def view_projects(self, req: Request) -> str:
        c = self.conn()
        rows = self.project_rows(c)
        c.close()
        names = {r["slug"]: r["naam"] for r in rows}
        groups = {s: [r for r in rows if r["status"] == s] for s in PROJECT_STATUS}
        body = ["<h1>Projecten</h1>"]
        n_focus = len(groups["focus"])
        body.append(f"<p class='hint'>{n_focus} in focus. Status wijzigen kan direct op de kaart.</p>")
        for s, label in (("focus", "Focus"), ("actief", "Actief")):
            if groups[s]:
                body.append(f"<h2 class='sec'>{label} <small>{len(groups[s])}</small></h2><div class='grid'>"
                            + "".join(self.project_card(req, p, names) for p in groups[s]) + "</div>")
        for s, label in (("gepauzeerd", "Gepauzeerd"), ("idee", "Idee"), ("archief", "Archief")):
            if groups[s]:
                body.append(f"<details class='fold'><summary>{label} <small>{len(groups[s])}</small></summary>"
                            f"<div class='grid'>" + "".join(self.project_card(req, p, names) for p in groups[s])
                            + "</div></details>")
        return self.page(req, "Projecten", "".join(body), "projecten")

    def view_project(self, req: Request, slug: str) -> Response:
        c = self.conn()
        p = c.execute("SELECT * FROM projects WHERE slug=?", (slug,)).fetchone()
        if not p:
            c.close()
            return Response(self.page(req, "Niet gevonden", "<div class='empty'>Project niet gevonden.</div>"),
                            "404 Not Found")
        who = req.query.get("eigenaar")
        sql = ("SELECT t.*, ? slug, ? projectnaam FROM tasks t WHERE project_id=? "
               + ("AND eigenaar=? " if who in ("Pascal", "Claude") else "")
               + "ORDER BY status='bezig' DESC, deadline IS NULL, deadline, id")
        args = [p["slug"], p["naam"], p["id"]] + ([who] if who in ("Pascal", "Claude") else [])
        tasks = c.execute(sql, args).fetchall()
        children = c.execute("SELECT slug, naam FROM projects WHERE ouder_slug=?", (slug,)).fetchall()
        sources = c.execute("SELECT DISTINCT bron FROM tasks WHERE project_id=? AND bron LIKE '%.md'",
                            (p["id"],)).fetchall()
        c.close()
        back = f"/project/{slug}" + (f"?eigenaar={who}" if who else "")
        open_t = [t for t in tasks if t["status"] in OPEN_STATUS]
        done_t = [t for t in tasks if t["status"] not in OPEN_STATUS]
        blocks: dict[str, list] = {}
        for t in open_t:
            blocks.setdefault(t["blok"] or "Overig", []).append(t)
        block_html = "".join(
            f"<details class='block' open><summary>{e(b)} <small>{len(ts)}</small></summary>"
            f"<ul class='tasks'>{''.join(self.task_row(req, t, back) for t in ts)}</ul></details>"
            for b, ts in blocks.items())
        if done_t:
            block_html += (f"<details class='block done'><summary>Afgerond of geschrapt <small>{len(done_t)}"
                           f"</small></summary><ul class='tasks'>"
                           f"{''.join(self.task_row(req, t, back) for t in done_t)}</ul></details>")
        filt = "".join(
            f"<a class='chip {'on' if (who or '') == v else ''}' href='/project/{e(slug)}"
            f"{f'?eigenaar={v}' if v else ''}'>{lbl}</a>"
            for v, lbl in (("", "Alles"), ("Pascal", "Pascal"), ("Claude", "Claude")))
        links = json.loads(p["links"] or "{}")
        link_html = "".join(f"<a class='chip' href='{e(u)}' rel='noopener' target='_blank'>{e(k)} ↗</a>"
                            for k, u in links.items() if str(u).startswith(("http://", "https://")))
        link_html += "".join(f"<a class='chip' href='{e(self.obsidian(s['bron']))}'>Vault: "
                             f"{e(Path(s['bron']).stem[:40])}</a>" for s in sources)
        link_html += "".join(f"<a class='chip' href='/project/{e(ch['slug'])}'>{e(ch['naam'])}</a>"
                             for ch in children)
        status = self.status_form(req, "/project/%s/status" % slug, "status", PROJECT_STATUS, p["status"], back,
                                  cls="pill")
        wat = "<p class='wat'>%s</p>" % e(p["wat"]) if p["wat"] else ""
        mdate = " · <b>%s</b>" % nl_date(p["mijlpaal_datum"], self.today()) if p["mijlpaal_datum"] else ""
        chips = "<div class='chips'>%s</div>" % link_html if link_html else ""
        links_text = "\n".join("%s = %s" % kv for kv in links.items())
        blocks_list = sorted({t["blok"] for t in tasks if t["blok"]})
        datalist = "".join(f"<option value='{e(b)}'>" for b in blocks_list)
        body = (
            f"<p class='crumb'><a href='/projecten'>← Projecten</a></p>"
            f"<div class='phead'><h1>{e(p['naam'])}</h1>"
            f"{status}</div>{wat}"
            f"<div class='mijlpaal-box'><span class='l'>Volgende mijlpaal</span>"
            f"<span>{e(p['mijlpaal'] or '—')}{mdate}</span></div>{chips}"
            f"<h2 class='sec'>Cijfers</h2><div class='empty small'>Nog niet gekoppeld. Live koppelingen "
            f"(Search Console, WordPress, YouTube, …) komen in fase 5.</div>"
            f"<h2 class='sec'>Taken <small>{len(open_t)} open</small></h2><div class='chips'>{filt}</div>"
            f"{block_html or '<div class=empty>Nog geen taken.</div>'}"
            f"<details class='fold add'><summary>+ Taak toevoegen</summary>"
            f"<form method='post' action='/taak/nieuw' class='stack'>{self.csrf_field(req)}"
            f"<input type='hidden' name='project' value='{e(slug)}'>"
            f"<input type='hidden' name='terug' value='{e(back)}'>"
            f"<label>Titel<input name='titel' required maxlength='300'></label>"
            f"<label>Blok<input name='blok' list='blokken'><datalist id='blokken'>{datalist}</datalist></label>"
            f"<div class='row'><label>Deadline<input type='date' name='deadline'></label>"
            f"<label>Eigenaar<select name='eigenaar'><option>Pascal</option><option>Claude</option></select></label></div>"
            f"<button class='btn'>Toevoegen</button></form></details>"
            f"<details class='fold'><summary>Project bewerken</summary>"
            f"<form method='post' action='/project/{e(slug)}' class='stack'>{self.csrf_field(req)}"
            f"<label>Naam<input name='naam' value='{e(p['naam'])}' required></label>"
            f"<label>Omschrijving<textarea name='wat' rows='3'>{e(p['wat'])}</textarea></label>"
            f"<label>Mijlpaal<input name='mijlpaal' value='{e(p['mijlpaal'])}'></label>"
            f"<label>Datum mijlpaal<input type='date' name='mijlpaal_datum' value='{e(p['mijlpaal_datum'])}'></label>"
            f"<label>Links <small>(één per regel: naam = https://…)</small><textarea name='links' rows='3'>"
            f"{e(links_text)}</textarea></label>"
            f"<label>Notities<textarea name='notities' rows='3'>{e(p['notities'])}</textarea></label>"
            f"<button class='btn'>Opslaan</button></form></details>")
        return Response(self.page(req, p["naam"], body, "projecten"))

    def view_tasks(self, req: Request) -> str:
        who = req.query.get("eigenaar")
        status = req.query.get("status", "open")
        c = self.conn()
        where = ["p.status IN ('focus','actief')" if req.query.get("alle") != "1" else "1=1"]
        args: list = []
        if who in ("Pascal", "Claude"):
            where.append("t.eigenaar=?")
            args.append(who)
        if status == "open":
            where.append("t.status IN ('open','bezig','wacht')")
        elif status in TASK_STATUS:
            where.append("t.status=?")
            args.append(status)
        rows = c.execute(
            "SELECT t.*, p.slug, p.naam projectnaam FROM tasks t JOIN projects p ON p.id=t.project_id "
            f"WHERE {' AND '.join(where)} ORDER BY t.status='bezig' DESC, t.deadline IS NULL, t.deadline, "
            "p.volgorde, t.id LIMIT 500", args).fetchall()
        c.close()
        q = lambda **kw: "/taken?" + "&".join(  # noqa: E731
            f"{k}={v}" for k, v in {**{"eigenaar": who or "", "status": status}, **kw}.items() if v)
        chips = "".join(f"<a class='chip {'on' if (who or '') == v else ''}' href='{q(eigenaar=v)}'>{l}</a>"
                        for v, l in (("", "Iedereen"), ("Pascal", "Pascal"), ("Claude", "Claude")))
        chips += "<span class='sep'></span>" + "".join(
            f"<a class='chip {'on' if status == v else ''}' href='{q(status=v)}'>{l}</a>"
            for v, l in (("open", "Open"), ("wacht", "Wacht"), ("klaar", "Klaar")))
        back = q()
        items = "".join(self.task_row(req, t, back, show_project=True) for t in rows)
        body = (f"<h1>Taken <small>{len(rows)}</small></h1><div class='chips'>{chips}</div>"
                f"<p class='hint'>Focus- en actieve projecten.</p>"
                + (f"<ul class='tasks'>{items}</ul>" if items else "<div class='empty'>Geen taken.</div>"))
        return self.page(req, "Taken", body, "taken")

    def view_task(self, req: Request, tid: int) -> Response:
        c = self.conn()
        t = c.execute("SELECT t.*, p.slug, p.naam projectnaam FROM tasks t JOIN projects p ON p.id=t.project_id "
                      "WHERE t.id=?", (tid,)).fetchone()
        projects = c.execute("SELECT slug, naam FROM projects ORDER BY volgorde").fetchall()
        blocks = [r[0] for r in c.execute("SELECT DISTINCT blok FROM tasks WHERE project_id=? AND blok "
                                           "IS NOT NULL ORDER BY blok", (t["project_id"],))] if t else []
        c.close()
        if not t:
            return Response(self.page(req, "Niet gevonden", "<div class='empty'>Taak niet gevonden.</div>"),
                            "404 Not Found")
        back = safe_back(req.query.get("terug"), f"/project/{t['slug']}")
        sel = lambda name, opts, cur: (  # noqa: E731
            f"<select name='{name}'>" + "".join(
                f"<option value='{e(v)}'{' selected' if v == cur else ''}>{e(l)}</option>" for v, l in opts)
            + "</select>")
        src = ""
        if t["bron"] and t["bron"].endswith(".md"):
            regel = " · regel %s" % t["bron_regel"] if t["bron_regel"] else ""
            src = (f"<p class='hint'>Bron: <a href='{e(self.obsidian(t['bron']))}'>{e(t['bron'])}</a>"
                   f"{regel}</p>")
        options = "".join("<option value='%s'>" % e(b) for b in blocks)
        prio = sel("prioriteit", [("", "—"), ("1", "hoog"), ("2", "normaal"), ("3", "laag")], str(t["prioriteit"] or ""))
        afgerond = " · afgerond %s" % nl_date(t["afgerond"]) if t["afgerond"] else ""
        body = (
            f"<p class='crumb'><a href='{e(back)}'>← Terug</a></p><h1 class='taskh'>{e(t['titel'])}</h1>{src}"
            f"<form method='post' action='/taak/{tid}' class='stack'>{self.csrf_field(req)}"
            f"<input type='hidden' name='terug' value='{e(back)}'>"
            f"<label>Titel<input name='titel' value='{e(t['titel'])}' required maxlength='300'></label>"
            f"<div class='row'><label>Status{sel('status', [(s, s) for s in TASK_STATUS], t['status'])}</label>"
            f"<label>Eigenaar{sel('eigenaar', [('Pascal', 'Pascal'), ('Claude', 'Claude')], t['eigenaar'])}</label></div>"
            f"<div class='row'><label>Deadline<input type='date' name='deadline' value='{e(t['deadline'])}'></label>"
            f"<label>Prioriteit{prio}</label></div>"
            f"<label>Project{sel('project', [(p['slug'], p['naam']) for p in projects], t['slug'])}</label>"
            f"<label>Blok<input name='blok' value='{e(t['blok'])}' list='bl'><datalist id='bl'>"
            f"{options}</datalist></label>"
            f"<label>Beschrijving<textarea name='beschrijving' rows='5'>{e(t['beschrijving'])}</textarea></label>"
            f"<button class='btn'>Opslaan</button></form>"
            f"<p class='hint'>Aangemaakt {nl_date(t['aangemaakt'])}"
            f"{afgerond}</p>")
        return Response(self.page(req, t["titel"], body, "taken"))

    def view_applications(self, req: Request) -> str:
        c = self.conn()
        rows = c.execute("SELECT * FROM applications ORDER BY te_bevestigen DESC, "
                         "sluitingsdatum IS NULL, sluitingsdatum, werkgever").fetchall()
        c.close()
        today = self.today()
        by_phase = {ph: [r for r in rows if r["fase"] == ph] for ph in PHASES}
        tracks = {tr: sum(1 for r in rows if r["spoor"] == tr) for tr in TRACKS}
        active = sum(len(by_phase[p]) for p in ("verstuurd", "reactie", "gesprek"))
        total = max(1, len(rows))
        track_bar = "".join(
            f"<span class='seg t{i}' title='{e(tr)}: {n}'><progress max='{total}' value='{n}'></progress>"
            f"<span>{e(tr)} <b>{n}</b></span></span>" for i, (tr, n) in enumerate(tracks.items()))
        unconfirmed = sum(r["te_bevestigen"] for r in rows)
        empty = "<div class='empty small'>—</div>"
        unconf = " · <b class='warnc'>%d te bevestigen</b>" % unconfirmed if unconfirmed else ""
        cols = []
        for ph in PHASES:
            cards = []
            for r in by_phase[ph]:
                flag = "<span class='tag warn'>bevestigen</span>" if r["te_bevestigen"] else ""
                sluit = ""
                if r["sluitingsdatum"]:
                    late = r["sluitingsdatum"] < today.isoformat()
                    sluit = f"<span class='tag {'late' if late else 'soon'}'>sluit {nl_date(r['sluitingsdatum'], today)}</span>"
                place = " · %s" % e(r["plaats"]) if r["plaats"] else ""
                nxt = "<div class='next'>→ %s</div>" % e(r["volgende_actie"]) if r["volgende_actie"] else ""
                move = self.status_form(req, "/sollicitatie/%s/fase" % r["id"], "fase", PHASES, ph,
                                        "/sollicitaties", PHASE_LABEL, "move")
                cards.append(
                    f"<article class='acard'><a href='/sollicitatie/{r['id']}' class='aw'>{e(r['werkgever'])}</a>"
                    f"<div class='af'>{e(r['functie'] or '')}{place}</div>"
                    f"<div class='meta'><span class='tag tr{TRACKS.index(r['spoor'])}'>{e(r['spoor'])}</span>{sluit}{flag}</div>"
                    f"{nxt}{move}"
                    f"</article>")
            cols.append(f"<section class='col ph-{ph}'><h3>{PHASE_LABEL[ph]} <small>{len(by_phase[ph])}</small></h3>"
                        f"{''.join(cards) or empty}</section>")
        body = (f"<div class='phead'><h1>Sollicitaties</h1><a class='btn small' href='/sollicitatie/nieuw'>+ Nieuw</a></div>"
                f"<p class='hint'>{len(rows)} totaal · {active} lopend · {len(by_phase['gesprek'])} gesprek"
                f"{unconf}</p>"
                f"<div class='tracks'>{track_bar}</div>"
                f"<div class='board'>{''.join(cols)}</div>")
        return self.page(req, "Sollicitaties", body, "sollicitaties")

    def view_application(self, req: Request, aid: str) -> Response:
        c = self.conn()
        a = None if aid == "nieuw" else c.execute("SELECT * FROM applications WHERE id=?", (int(aid),)).fetchone()
        c.close()
        if aid != "nieuw" and not a:
            return Response(self.page(req, "Niet gevonden", "<div class='empty'>Niet gevonden.</div>"),
                            "404 Not Found")
        g = (lambda k: a[k]) if a else (lambda k: None)

        def inp(name, label, typ="text"):
            req_attr = " required" if name == "werkgever" else ""
            return f"<label>{label}<input type='{typ}' name='{name}' value='{e(g(name))}'{req_attr}></label>"

        sel = lambda name, opts, cur, labels=None: (  # noqa: E731
            f"<select name='{name}'>" + "".join(
                f"<option value='{e(o)}'{' selected' if o == cur else ''}>{e((labels or {}).get(o, o))}</option>"
                for o in opts) + "</select>")
        confirm = ""
        if a and a["te_bevestigen"]:
            confirm = ("<label class='cb'><input type='checkbox' name='bevestigd' value='1'> "
                       "Status klopt (markering 'bevestigen' weghalen)</label>")
        links = ""
        if a:
            for k, lbl in (("vacature_link", "Vacature"), ("brief_link", "Brief"), ("cv_bestand", "CV")):
                v = a[k]
                if v and v.startswith(("http://", "https://")):
                    links += f"<a class='chip' href='{e(v)}' target='_blank' rel='noopener'>{lbl} ↗</a>"
                elif v and v.startswith("[["):
                    links += f"<a class='chip' href='{e(self.obsidian(v.strip('[]') + '.md'))}'>{lbl} (vault)</a>"
        chips = "<div class='chips'>%s</div>" % links if links else ""
        body = (
            f"<p class='crumb'><a href='/sollicitaties'>← Sollicitaties</a></p>"
            f"<h1>{e(a['werkgever']) if a else 'Nieuwe sollicitatie'}</h1>"
            f"{chips}"
            f"<form method='post' action='/sollicitatie/{aid}' class='stack'>{self.csrf_field(req)}"
            f"{inp('werkgever', 'Werkgever')}"
            f"{inp('functie', 'Functie')}"
            f"<div class='row'>{inp('plaats', 'Plaats')}<label>Spoor{sel('spoor', TRACKS, g('spoor') or 'overig')}</label></div>"
            f"<div class='row'><label>Fase{sel('fase', PHASES, g('fase') or 'te_doen', PHASE_LABEL)}</label>"
            f"{inp('sluitingsdatum', 'Sluitingsdatum', 'date')}</div>{confirm}"
            f"{inp('volgende_actie', 'Volgende actie')}{inp('contactpersoon', 'Contactpersoon')}"
            f"{inp('vacature_link', 'Link vacature')}{inp('brief_link', 'Brief (link of [[notitie]])')}"
            f"{inp('cv_bestand', 'CV-bestand')}"
            f"<label>Notities<textarea name='notities' rows='5'>{e(g('notities'))}</textarea></label>"
            f"<button class='btn'>Opslaan</button></form>")
        return Response(self.page(req, a["werkgever"] if a else "Nieuwe sollicitatie", body, "sollicitaties"))

    # ------------------------------------------------------------ actions
    def post(self, req: Request, p: str) -> Response:
        f = req.form
        back = safe_back(f.get("terug"))
        parts = p.strip("/").split("/")
        c = self.conn()
        try:
            if p == "/logout":
                r = redirect("/login")
                r.headers.append(("Set-Cookie", "sessie=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"))
                return r
            if parts[0] == "project" and len(parts) == 3 and parts[2] == "status":
                if f.get("status") in PROJECT_STATUS:
                    c.execute("UPDATE projects SET status=?, bijgewerkt=datetime('now','localtime') WHERE slug=?",
                              (f["status"], parts[1]))
                    self.log(c, "project_status", None, {"project": parts[1], "naar": f["status"]})
                return redirect(back)
            if parts[0] == "project" and len(parts) == 2:
                links = {}
                for line in f.get("links", "").splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        if k.strip() and v.strip():
                            links[k.strip()] = v.strip()
                c.execute("UPDATE projects SET naam=?, wat=?, mijlpaal=?, mijlpaal_datum=?, links=?, notities=?, "
                          "bijgewerkt=datetime('now','localtime') WHERE slug=?",
                          (f.get("naam") or parts[1], f.get("wat") or None, f.get("mijlpaal") or None,
                           f.get("mijlpaal_datum") or None, json.dumps(links, ensure_ascii=False),
                           f.get("notities") or None, parts[1]))
                return redirect(f"/project/{parts[1]}")
            if p == "/taak/nieuw":
                proj = c.execute("SELECT id FROM projects WHERE slug=?", (f.get("project"),)).fetchone()
                titel = (f.get("titel") or "").strip()
                if proj and titel:
                    cur = c.execute(
                        "INSERT INTO tasks (project_id, titel, blok, deadline, eigenaar, bron) "
                        "VALUES (?,?,?,?,?,'dashboard')",
                        (proj["id"], titel[:300], f.get("blok") or None, f.get("deadline") or None,
                         f.get("eigenaar") if f.get("eigenaar") in ("Pascal", "Claude") else "Pascal"))
                    self.log(c, "task_created", cur.lastrowid, {"bron": "dashboard"})
                return redirect(back)
            if parts[0] == "taak" and len(parts) == 3 and parts[2] == "status" and parts[1].isdigit():
                self.set_task_status(c, int(parts[1]), f.get("status"))
                return redirect(back)
            if parts[0] == "taak" and len(parts) == 2 and parts[1].isdigit():
                tid = int(parts[1])
                proj = c.execute("SELECT id FROM projects WHERE slug=?", (f.get("project"),)).fetchone()
                prio = f.get("prioriteit")
                c.execute("UPDATE tasks SET titel=?, beschrijving=?, blok=?, deadline=?, eigenaar=?, prioriteit=?, "
                          "project_id=COALESCE(?, project_id), bijgewerkt=datetime('now','localtime') WHERE id=?",
                          ((f.get("titel") or "").strip()[:300] or "(zonder titel)", f.get("beschrijving") or None,
                           f.get("blok") or None, f.get("deadline") or None,
                           f.get("eigenaar") if f.get("eigenaar") in ("Pascal", "Claude") else "Pascal",
                           int(prio) if prio in ("1", "2", "3") else None, proj["id"] if proj else None, tid))
                self.set_task_status(c, tid, f.get("status"))
                return redirect(back)
            if parts[0] == "sollicitatie" and len(parts) == 3 and parts[2] == "fase" and parts[1].isdigit():
                self.set_phase(c, int(parts[1]), f.get("fase"))
                return redirect(back)
            if parts[0] == "sollicitatie" and len(parts) == 2:
                vals = {k: (f.get(k) or "").strip() or None for k in (
                    "werkgever", "functie", "plaats", "sluitingsdatum", "volgende_actie", "contactpersoon",
                    "vacature_link", "brief_link", "cv_bestand", "notities")}
                vals["spoor"] = f.get("spoor") if f.get("spoor") in TRACKS else "overig"
                if not vals["werkgever"]:
                    return redirect(f"/sollicitatie/{parts[1]}")
                if parts[1] == "nieuw":
                    vals["fase"] = f.get("fase") if f.get("fase") in PHASES else "te_doen"
                    vals["bron"] = "dashboard"
                    cur = c.execute(f"INSERT INTO applications ({', '.join(vals)}) VALUES "
                                    f"({', '.join('?' * len(vals))})", tuple(vals.values()))
                    if vals["fase"] != "te_doen":
                        self.log(c, "application_phase", cur.lastrowid, {"van": None, "naar": vals["fase"]})
                    return redirect("/sollicitaties")
                aid = int(parts[1])
                sets = ", ".join(f"{k}=?" for k in vals)
                c.execute(f"UPDATE applications SET {sets}, bijgewerkt=datetime('now','localtime') WHERE id=?",
                          (*vals.values(), aid))
                if f.get("bevestigd") == "1":
                    c.execute("UPDATE applications SET te_bevestigen=0 WHERE id=?", (aid,))
                self.set_phase(c, aid, f.get("fase"))
                return redirect(f"/sollicitatie/{aid}")
            return Response("Onbekende actie", "404 Not Found", ctype="text/plain; charset=utf-8")
        finally:
            c.commit()
            c.close()

    def log(self, c, soort, object_id, details) -> None:
        c.execute("INSERT INTO events(soort, object_id, details) VALUES (?,?,?)",
                  (soort, object_id, json.dumps(details, ensure_ascii=False)))

    def set_task_status(self, c, tid: int, status: str | None) -> None:
        if status not in TASK_STATUS:
            return
        old = c.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
        if not old or old["status"] == status:
            return
        c.execute("UPDATE tasks SET status=?, afgerond=CASE WHEN ?='klaar' THEN datetime('now','localtime') "
                  "ELSE NULL END, bijgewerkt=datetime('now','localtime') WHERE id=?", (status, status, tid))
        self.log(c, "task_status", tid, {"van": old["status"], "naar": status})

    def set_phase(self, c, aid: int, fase: str | None) -> None:
        if fase not in PHASES:
            return
        old = c.execute("SELECT fase FROM applications WHERE id=?", (aid,)).fetchone()
        if not old or old["fase"] == fase:
            return
        c.execute("UPDATE applications SET fase=?, bijgewerkt=datetime('now','localtime') WHERE id=?", (fase, aid))
        self.log(c, "application_phase", aid, {"van": old["fase"], "naar": fase})

    # ------------------------------------------------------------ login
    def login(self, req: Request) -> Response:
        if not self.require_login:
            return redirect("/")
        msg = ""
        if req.method == "POST":
            ip = req.environ.get("REMOTE_ADDR", "")
            c = self.conn()
            now = time.time()
            c.execute("DELETE FROM login_attempts WHERE tijd<?", (now - 86400,))
            recent_ip = c.execute("SELECT COUNT(*) FROM login_attempts WHERE ip=? AND tijd>?",
                                  (ip, now - 900)).fetchone()[0]
            recent_all = c.execute("SELECT COUNT(*) FROM login_attempts WHERE tijd>?", (now - 900,)).fetchone()[0]
            if recent_ip >= 5 or recent_all >= 30:
                c.commit()
                c.close()
                return Response(self.login_page("Te veel pogingen. Probeer het over 15 minuten opnieuw."),
                                "429 Too Many Requests")
            if self.password_hash and check_password(req.form.get("wachtwoord", ""), self.password_hash):
                c.commit()
                c.close()
                payload = str(int(now) + SESSION_DAYS * 86400)
                cookie = (f"sessie={payload}.{self.sign(payload)}; Max-Age={SESSION_DAYS * 86400}; Path=/; "
                          f"HttpOnly; SameSite=Strict" + ("; Secure" if req.https else ""))
                r = redirect("/")
                r.headers.append(("Set-Cookie", cookie))
                return r
            c.execute("INSERT INTO login_attempts(tijd, ip) VALUES (?,?)", (now, ip))
            c.commit()
            c.close()
            msg = "Onjuist wachtwoord." if self.password_hash else \
                "Er is nog geen wachtwoord ingesteld (DASHBOARD_PASSWORD_HASH)."
        return Response(self.login_page(msg))

    def login_page(self, msg: str) -> str:
        return ("<!DOCTYPE html><html lang='nl'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<meta name='robots' content='noindex'><title>Inloggen · Dashboard</title>"
                "<link rel='stylesheet' href='/style.css'></head><body class='login'><main>"
                "<form method='post' action='/login' class='stack loginbox'><h1>Dashboard</h1>"
                f"{f'<p class=warnc>{e(msg)}</p>' if msg else ''}"
                "<label>Wachtwoord<input type='password' name='wachtwoord' autocomplete='current-password' "
                "required autofocus></label><button class='btn'>Inloggen</button></form></main></body></html>")

    # ------------------------------------------------------------ API (laptop sync)
    def api(self, req: Request, p: str) -> Response:
        auth = req.environ.get("HTTP_AUTHORIZATION", "")
        if not self.api_key or not hmac.compare_digest(auth, f"Bearer {self.api_key}"):
            return Response(json.dumps({"fout": "niet geautoriseerd"}), "401 Unauthorized",
                            ctype="application/json")
        if p == "/api/import" and req.method == "POST":
            data = json.loads(req.body.decode("utf-8"))
            c = self.conn()
            known = {r[0] for r in c.execute("SELECT slug FROM projects")}
            plan = importer.Plan(tasks=[t for t in data.get("tasks", []) if t.get("project") in known],
                                 applications=data.get("applications", []))
            result = importer.apply(c, plan)
            n = 0
            for slug, day in (data.get("activiteit") or {}).items():
                n += c.execute("UPDATE projects SET laatste_activiteit=? WHERE slug=? AND "
                               "(laatste_activiteit IS NULL OR laatste_activiteit<?)", (day, slug, day)).rowcount
            c.commit()
            c.close()
            result["activiteit_bijgewerkt"] = n
            return Response(json.dumps(result), ctype="application/json")
        return Response(json.dumps({"fout": "onbekend"}), "404 Not Found", ctype="application/json")


def from_env() -> App:
    """App configured from environment variables (hosting / passenger_wsgi.py)."""
    return App(
        os.environ.get("DASHBOARD_DB", str(Path(__file__).resolve().parent.parent / "data" / "dashboard.db")),
        secret=os.environ.get("DASHBOARD_SECRET"),
        password_hash=os.environ.get("DASHBOARD_PASSWORD_HASH"),
        api_key=os.environ.get("DASHBOARD_API_KEY"),
        require_login=os.environ.get("DASHBOARD_LOGIN", "1") != "0",
        vault_name=os.environ.get("DASHBOARD_VAULT_NAME", "Obsidian Vault"),
    )
