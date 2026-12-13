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

from . import db, importer, seed, service

TASK_STATUS = ["open", "bezig", "wacht", "klaar", "geschrapt"]
OPEN_STATUS = ("open", "bezig", "wacht")
PROJECT_STATUS = ["focus", "actief", "gepauzeerd", "idee", "archief"]
PHASES = ["te_doen", "verstuurd", "reactie", "gesprek", "aanbod", "afgewezen", "vervallen"]
PHASE_LABEL = {"te_doen": "Te doen", "verstuurd": "Verstuurd", "reactie": "Reactie",
               "gesprek": "Gesprek", "aanbod": "Aanbod", "afgewezen": "Afgewezen",
               "vervallen": "Vervallen"}
TRACKS = ["marketing/SEA", "techniek/handwerk", "overig"]
WEEKDAYS_NL = ["maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"]
MONTHS_NL = ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
             "september", "oktober", "november", "december"]
SESSION_DAYS = 30
CLAUDE_TAG = " <span class='tag claude'>Claude</span>"
MAX_BODY = 5 * 1024 * 1024

STATIC = Path(__file__).parent / "static"


def e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def nl_num(v) -> str:
    """1234.5 -> '1.235' (Dutch thousands separator)."""
    return f"{v:,.0f}".replace(",", ".")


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


def add_query(url: str, key: str, value) -> str:
    base, _, frag = url.partition("#")
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{key}={quote(str(value))}" + (f"#{frag}" if frag else "")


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
        service.ensure(conn)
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
        if p == "/overzicht":
            return Response(self.view_overview(req))
        if p == "/inbox":
            return Response(self.view_inbox(req))
        if p == "/week":
            return Response(self.view_week(req))
        if p == "/zoek":
            return Response(self.view_search(req))
        if p == "/snel":
            return Response(self.view_quick(req))
        if p == "/project":
            slug = req.query.get("p", "")
            return redirect(f"/project/{quote(slug)}" if slug else "/overzicht")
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
    NAV = [("/", "Vandaag", "vandaag"), ("/overzicht", "Overzicht", "overzicht"),
           ("/taken", "Taken", "taken"), ("/sollicitaties", "Sollicitaties", "sollicitaties"),
           ("/inbox", "Inbox", "inbox")]
    NAV_ICONS = {
        "vandaag": "<path d='M4 6h16M4 12h16M4 18h10'/>",
        "overzicht": "<rect x='3' y='3' width='8' height='8' rx='2'/><rect x='13' y='3' width='8' height='8' rx='2'/>"
                     "<rect x='3' y='13' width='8' height='8' rx='2'/><rect x='13' y='13' width='8' height='8' rx='2'/>",
        "taken": "<path d='M4 7l3 3 5-6M4 17l3 3 5-6M15 8h6M15 18h6'/>",
        "sollicitaties": "<rect x='3' y='4' width='5' height='16' rx='1.5'/><rect x='10' y='4' width='5' height='10' rx='1.5'/>"
                         "<rect x='17' y='4' width='4' height='13' rx='1.5'/>",
        "inbox": "<path d='M3 13l3-8h12l3 8v6H3z'/><path d='M3 13h5l1 3h6l1-3h5'/>",
    }

    def page(self, req: Request, title: str, body: str, active: str = "", project: str | None = None) -> str:
        c = self.conn()
        projects = c.execute("SELECT slug, naam, status FROM projects ORDER BY volgorde, naam").fetchall()
        pending = c.execute("SELECT COUNT(*) FROM inbox WHERE status='open'").fetchone()[0]
        c.close()
        badge = {"inbox": pending}
        nav = "".join(
            f"<a href='{href}' class='{'on' if key == active else ''}'>"
            f"<svg viewBox='0 0 24 24' aria-hidden='true'>{self.NAV_ICONS[key]}</svg><span>{label}</span>"
            f"{f'<b class=badge>{badge[key]}</b>' if badge.get(key) else ''}</a>"
            for href, label, key in self.NAV)
        groups = []
        for st in PROJECT_STATUS:
            opts = "".join(f"<option value='{e(r['slug'])}'{' selected' if r['slug'] == project else ''}>"
                           f"{e(r['naam'])}</option>" for r in projects if r["status"] == st)
            if opts:
                groups.append(f"<optgroup label='{st.capitalize()}'>{opts}</optgroup>")
        picker = (f"<form method='get' action='/project' class='picker'>"
                  f"<select name='p' data-auto aria-label='Project kiezen'>"
                  f"<option value=''{'' if project else ' selected'}>Project kiezen…</option>{''.join(groups)}"
                  f"</select><button class='btn small autobtn'>Ga</button></form>")
        logout = ""
        if self.require_login:
            logout = (f"<form method='post' action='/logout' class='logout'>{self.csrf_field(req)}"
                      f"<button class='link'>Uitloggen</button></form>")
        toast = self.toast(req)
        here = req.path + (("?" + req.environ.get("QUERY_STRING", "")) if req.environ.get("QUERY_STRING") else "")
        here = here.split("ongedaan=")[0].split("toegevoegd=")[0].rstrip("?&") or "/"
        fab = (f"<a class='fab' href='/snel?terug={quote(here)}{'&p=' + quote(project) if project else ''}' "
               f"aria-label='Snel een taak toevoegen'><svg viewBox='0 0 24 24' aria-hidden='true'>"
               f"<path d='M12 5v14M5 12h14'/></svg></a>")
        search = ("<a class='searchlink' href='/zoek' aria-label='Zoeken'><svg viewBox='0 0 24 24' aria-hidden='true'>"
                  "<circle cx='11' cy='11' r='6.5'/><path d='M16 16l4.5 4.5'/></svg></a>")
        return (f"<!DOCTYPE html><html lang='nl'><head><meta charset='utf-8'>"
                f"<meta name='viewport' content='width=device-width,initial-scale=1,viewport-fit=cover'>"
                f"<meta name='theme-color' content='#0b0d10'><meta name='robots' content='noindex'>"
                f"<link rel='manifest' href='/manifest.webmanifest'><link rel='icon' href='/icon.svg'>"
                f"<link rel='apple-touch-icon' href='/icon.svg'>"
                f"<title>{e(title)} · Dashboard</title><link rel='stylesheet' href='/style.css'>"
                f"<script src='/app.js' defer></script></head><body>"
                f"<header class='top'><a class='brand' href='/'>Dashboard</a>{picker}{search}<nav class='nav'>{nav}</nav>"
                f"{logout}</header><main>{body}</main>{toast}{fab}</body></html>")

    def toast(self, req: Request) -> str:
        """Banner after an action: undo a status change, or confirm a quick add."""
        undo = req.query.get("ongedaan", "")
        added = req.query.get("toegevoegd", "")
        c = self.conn()
        try:
            if "-" in undo:
                tid, old = undo.split("-", 1)
                if tid.isdigit() and old in TASK_STATUS:
                    t = c.execute("SELECT titel, status FROM tasks WHERE id=?", (int(tid),)).fetchone()
                    if t and t["status"] != old:
                        back = req.path + (("?" + req.environ["QUERY_STRING"]) if req.environ.get("QUERY_STRING") else "")
                        back = back.split("ongedaan=")[0].rstrip("?&") or "/"
                        return (f"<div class='toast' role='status'><span>{e(t['titel'][:60])} → <b>{e(t['status'])}</b></span>"
                                f"<form method='post' action='/taak/{tid}/status'>{self.csrf_field(req)}"
                                f"<input type='hidden' name='status' value='{e(old)}'>"
                                f"<input type='hidden' name='terug' value='{e(back)}'>"
                                f"<input type='hidden' name='stil' value='1'>"
                                f"<button class='btn small'>Ongedaan</button></form></div>")
            if added.isdigit():
                t = c.execute("SELECT titel FROM tasks WHERE id=?", (int(added),)).fetchone()
                if t:
                    return (f"<div class='toast' role='status'><span>Toegevoegd: <b>{e(t['titel'][:60])}</b></span>"
                            f"<a class='btn small ghost' href='/taak/{added}'>Bewerken</a></div>")
        finally:
            c.close()
        return ""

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

    def task_row(self, req: Request, t, back: str, show_project: bool = False, extra: str = "") -> str:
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
        if t["wacht_tot"] and t["wacht_tot"] > today.isoformat() and not done:
            meta.append(f"<span class='tag'>wacht tot {nl_date(t['wacht_tot'], today)}</span>")
        if t["prioriteit"] == 1:
            meta.append("<span class='tag warn'>hoog</span>")
        if extra:
            meta.append(extra)
        new_status = "open" if done else "klaar"
        on = t["top_datum"] == today.isoformat()
        star = "" if done else (
            f"<form method='post' action='/taak/{t['id']}/top' class='starf'>{self.csrf_field(req)}"
            f"<input type='hidden' name='terug' value='{e(back)}'>"
            f"<button class='star {'on' if on else ''}' aria-label='{'Uit top 3 halen' if on else 'In top 3 van vandaag'}'"
            f" title='{'Uit top 3' if on else 'Top 3 vandaag'}'>"
            f"<svg viewBox='0 0 24 24' aria-hidden='true'><path d='M12 3.5l2.6 5.3 5.9.9-4.2 4.1 1 5.8L12 16.9"
            f"l-5.3 2.7 1-5.8-4.2-4.1 5.9-.9z'/></svg></button></form>")
        check = (f"<form method='post' action='/taak/{t['id']}/status' class='check'>{self.csrf_field(req)}"
                 f"<input type='hidden' name='status' value='{new_status}'>"
                 f"<input type='hidden' name='terug' value='{e(back)}'>"
                 f"<button class='tick {'done' if done else ''}' aria-label="
                 f"'{'Heropenen' if done else 'Afvinken'}'></button></form>")
        return (f"<li class='task {'is-done' if done else ''}'>{check}"
                f"<a class='body' href='/taak/{t['id']}?terug={quote(back)}'>"
                f"<span class='title'>{e(t['titel'])}</span>"
                f"<span class='meta'>{''.join(meta)}</span></a>{star}</li>")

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

    def signals_html(self, req: Request, c, back: str) -> str:
        sig = service.focus_signals(c, self.today())
        out = []
        if sig["te_veel"]:
            out.append(f"<div class='signal'><b>{len(sig['focus'])} projecten in focus</b> "
                       f"<span class='muted'>({e(', '.join(sig['focus']))}). Afgesproken maximum: "
                       f"{sig['max_focus']}. Welke kan naar actief?</span>"
                       f"<a class='btn small ghost' href='/overzicht'>Kiezen</a></div>")
        for q in sig["stil"][:3]:
            when = f"{q['dagen']} dagen geen activiteit" if q["dagen"] is not None else "nog geen activiteit gezien"
            out.append(
                f"<div class='signal'><span><b>{e(q['naam'])}</b> <span class='muted'>({e(q['status'])}): {when}. "
                f"Pauzeren?</span></span><span class='pbtns'>"
                f"<form method='post' action='/project/{e(q['slug'])}/status'>{self.csrf_field(req)}"
                f"<input type='hidden' name='status' value='gepauzeerd'><input type='hidden' name='terug' value='{e(back)}'>"
                f"<button class='btn small'>Pauzeren</button></form>"
                f"<form method='post' action='/project/{e(q['slug'])}/stil-negeren'>{self.csrf_field(req)}"
                f"<input type='hidden' name='terug' value='{e(back)}'>"
                f"<button class='btn small ghost'>Niet nu</button></form></span></div>")
        return f"<div class='signals'>{''.join(out)}</div>" if out else ""

    def view_today(self, req: Request) -> str:
        c = self.conn()
        today = self.today()
        t = today.isoformat()
        s = self.month_stats(c, today)
        base = ("SELECT t.*, p.slug, p.naam projectnaam, p.status pstatus FROM tasks t "
                "JOIN projects p ON p.id=t.project_id ")
        awake = "(t.wacht_tot IS NULL OR t.wacht_tot<=?)"

        top = c.execute(base + "WHERE t.top_datum=? AND t.status IN ('open','bezig','wacht','klaar') "
                        "ORDER BY t.status='klaar', t.id", (t,)).fetchall()
        top_open = [x for x in top if x["status"] != "klaar"]
        suggestions = []
        if len(top_open) < 3:
            suggestions = c.execute(
                base + f"WHERE t.status IN ('open','bezig') AND t.eigenaar='Pascal' AND {awake} "
                "AND (t.top_datum IS NULL OR t.top_datum<?) AND p.status IN ('focus','actief') "
                "AND (t.top_datum IS NOT NULL OR t.status='bezig' OR t.prioriteit=1 OR t.deadline<=? "
                "     OR t.id=p.volgende_taak) "
                "ORDER BY t.top_datum IS NOT NULL DESC, t.deadline IS NULL, t.deadline, t.status='bezig' DESC, "
                "p.status='focus' DESC, p.volgorde LIMIT 5",
                (t, t, (today + dt.timedelta(days=3)).isoformat())).fetchall()
            if len(suggestions) < 3:  # fall back to each focus project's next step
                seen = {x["id"] for x in suggestions} | {x["id"] for x in top}
                for p in c.execute("SELECT * FROM projects WHERE status='focus' ORDER BY volgorde"):
                    step, _ = service.next_step(c, p, self.today())
                    if step and step["id"] not in seen and step["eigenaar"] == "Pascal" and (
                            not step["wacht_tot"] or step["wacht_tot"] <= t):
                        suggestions.append(c.execute(base + "WHERE t.id=?", (step["id"],)).fetchone())
                        seen.add(step["id"])
                    if len(suggestions) >= 5:
                        break

        def why(x):
            if x["top_datum"] and x["top_datum"] < t:
                return "<span class='tag warn'>gisteren niet af</span>" if x["top_datum"] == (
                    today - dt.timedelta(days=1)).isoformat() else "<span class='tag warn'>eerder in top 3</span>"
            return ""

        top_html = "".join(self.task_row(req, x, "/", True) for x in top)
        sugg_html = "".join(self.task_row(req, x, "/", True, extra=why(x)) for x in suggestions)
        full = ("<p class='warnc small'>Je top 3 is vol. Haal er eerst een uit (ster) of vink er een af.</p>"
                if req.query.get("top") == "vol" else "")
        top_block = (f"<h2 class='sec'>Top 3 vandaag <small>{len(top_open)}/3</small></h2>{full}"
                     + (f"<ul class='tasks top3'>{top_html}</ul>" if top else
                        "<div class='empty small'>Kies hieronder maximaal drie taken met de ster.</div>")
                     + (f"<h3 class='sub'>Suggesties</h3><ul class='tasks'>{sugg_html}</ul>"
                        if suggestions and len(top_open) < 3 else ""))

        follow = c.execute("SELECT * FROM applications WHERE opvolgen_op IS NOT NULL AND opvolgen_op<=? "
                           "AND fase IN ('verstuurd','reactie','gesprek') ORDER BY opvolgen_op", (t,)).fetchall()
        follow_html = ""
        if follow:
            items = "".join(
                f"<li class='prop'><div class='ptext'><a href='/sollicitatie/{a['id']}'><b>{e(a['werkgever'])}</b></a>"
                f"<span class='muted small'>{e(a['functie'] or '')} · {PHASE_LABEL[a['fase']].lower()}"
                f"{' sinds ' + nl_date(a['verstuurd_op'], today) if a['verstuurd_op'] else ''} · "
                f"{e(a['volgende_actie'] or 'nabellen of mailen')}</span></div><div class='pbtns'>"
                f"<form method='post' action='/sollicitatie/{a['id']}/opvolgen'>{self.csrf_field(req)}"
                f"<input type='hidden' name='dagen' value='7'><button class='btn small'>Gedaan, +7 dagen</button></form>"
                f"<form method='post' action='/sollicitatie/{a['id']}/fase'>{self.csrf_field(req)}"
                f"<input type='hidden' name='fase' value='reactie'><input type='hidden' name='terug' value='/'>"
                f"<button class='btn small ghost'>Reactie gehad</button></form></div></li>" for a in follow)
            follow_html = f"<h2 class='sec'>Sollicitaties opvolgen <small>{len(follow)}</small></h2><ul class='props'>{items}</ul>"

        horizon = (today + dt.timedelta(days=14)).isoformat()
        rows = c.execute(base + f"WHERE t.status IN ('open','bezig','wacht') AND t.deadline IS NOT NULL "
                         f"AND t.deadline<=? AND {awake} AND (t.top_datum IS NULL OR t.top_datum<>?) "
                         "ORDER BY t.deadline, p.volgorde", (horizon, t, t)).fetchall()
        apps = c.execute(
            "SELECT * FROM applications WHERE sluitingsdatum IS NOT NULL AND sluitingsdatum<=? "
            "AND sluitingsdatum>=? AND fase='te_doen' ORDER BY sluitingsdatum", (horizon, t)).fetchall()
        milestones = c.execute(
            "SELECT * FROM projects WHERE mijlpaal_datum BETWEEN ? AND ? AND status IN ('focus','actief') "
            "ORDER BY mijlpaal_datum", (t, horizon)).fetchall()
        deadlines = "".join(self.task_row(req, x, "/", show_project=True) for x in rows)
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

        steps = []
        for p in c.execute("SELECT * FROM projects WHERE status='focus' ORDER BY volgorde"):
            step, pinned = service.next_step(c, p, self.today())
            if step:
                row = c.execute(base + "WHERE t.id=?", (step["id"],)).fetchone()
                steps.append(self.task_row(req, row, "/", True,
                                           extra="<span class='tag acc'>vastgezet</span>" if pinned else ""))
        mine = c.execute(
            base + f"WHERE t.status IN ('open','bezig','wacht') AND t.eigenaar='Pascal' AND p.status='focus' "
            f"AND {awake} ORDER BY t.status='bezig' DESC, t.deadline IS NULL, t.deadline, "
            "COALESCE(t.prioriteit,2), p.volgorde, t.id LIMIT 30", (t,)).fetchall()
        sleeping = c.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('open','bezig','wacht') AND wacht_tot>?",
                             (t,)).fetchone()[0]
        claude_n = c.execute("SELECT COUNT(*) FROM tasks WHERE eigenaar='Claude' "
                             "AND status IN ('open','bezig','wacht')").fetchone()[0]
        signals = self.signals_html(req, c, "/")
        c.close()

        def tile(value, label, sub=""):
            return (f"<div class='tile'><div class='n'>{value}</div><div class='l'>{label}</div>"
                    f"{f'<div class=s>{sub}</div>' if sub else ''}</div>")

        omzet = f"€ {nl_num(s['omzet'][0])}" if s["omzet"][1] else "—"
        bezoekers = nl_num(s['bezoekers'][0]) if s["bezoekers"][1] else "—"
        tiles = (tile(s["afgerond"], "taken afgerond", f"{s['nieuw']} nieuw erbij")
                 + tile(s["gesprekken"], "sollicitatiegesprekken")
                 + tile(omzet, "omzet eigen projecten", "" if s["omzet"][1] else "niet gekoppeld")
                 + tile(bezoekers, "bezoekers", "" if s["bezoekers"][1] else "niet gekoppeld"))
        month = MONTHS_NL[today.month - 1]
        body = (f"<h1>Vandaag <small>{WEEKDAYS_NL[today.weekday()]} {today.day} {month}</small></h1>"
                f"{signals}{top_block}{follow_html}"
                f"<h2 class='sec'>Deadlines komende 14 dagen</h2>"
                + (f"<ul class='tasks'>{deadlines}{extra}</ul>" if deadlines or extra
                   else "<div class='empty small'>Geen deadlines in de komende 14 dagen.</div>")
                + (f"<h2 class='sec'>Volgende stap per focusproject</h2><ul class='tasks'>{''.join(steps)}</ul>"
                   if steps else "")
                + f"<h2 class='sec'>Focus {month}</h2><div class='tiles'>{tiles}</div>"
                + f"<details class='fold'><summary>Alle taken voor jou in focusprojecten <small>{len(mine)}"
                  f"{'+' if len(mine) == 30 else ''}</small></summary>"
                + (f"<ul class='tasks'>{''.join(self.task_row(req, x, '/', True) for x in mine)}</ul>"
                   if mine else "<div class='empty small'>Niets open.</div>")
                + "</details>"
                + f"<p class='more'><a href='/week'>Weekoverzicht →</a>"
                  f"{f' · <a href=/taken?eigenaar=Claude>{claude_n} taken voor Claude →</a>' if claude_n else ''}"
                  f"{f' · {sleeping} taken wachten' if sleeping else ''}</p>")
        return self.page(req, "Vandaag", body, "vandaag")

    def project_rows(self, c):
        return c.execute(
            "SELECT p.*, "
            "COALESCE(SUM(t.status IN ('open','bezig','wacht')),0) open_n, "
            "COALESCE(SUM(t.status='klaar'),0) klaar_n, "
            "MIN(CASE WHEN t.status IN ('open','bezig','wacht') THEN t.deadline END) volgende "
            "FROM projects p LEFT JOIN tasks t ON t.project_id=p.id GROUP BY p.id "
            "ORDER BY p.volgorde, p.naam").fetchall()

    def project_card(self, req: Request, p, names: dict, steps: dict | None = None) -> str:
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
        step = (steps or {}).get(p["slug"])
        step_html = (f"<a class='nextstep' href='/taak/{step['id']}?terug=/projecten'><span class='muted'>Volgende stap</span>"
                     f"{e(step['titel'])}</a>") if step else ""
        return (f"<article class='card status-{p['status']}'>"
                f"<div class='card-head'><a href='/project/{e(p['slug'])}' class='pname'>{e(p['naam'])}</a>"
                f"{status}</div>{parent}{mijlpaal}{step_html}"
                f"{bar}<p class='facts'>{' · '.join(facts)}</p></article>")

    def view_projects(self, req: Request) -> str:
        c = self.conn()
        rows = self.project_rows(c)
        steps = {r["slug"]: service.next_step(c, r, self.today())[0] for r in rows}
        signals = self.signals_html(req, c, "/projecten")
        c.close()
        names = {r["slug"]: r["naam"] for r in rows}
        groups = {s: [r for r in rows if r["status"] == s] for s in PROJECT_STATUS}
        body = ["<h1>Projecten</h1>"]
        n_focus = len(groups["focus"])
        body.append(f"<p class='hint'>{n_focus} in focus. Status wijzigen kan direct op de kaart.</p>{signals}")
        for s, label in (("focus", "Focus"), ("actief", "Actief")):
            if groups[s]:
                body.append(f"<h2 class='sec'>{label} <small>{len(groups[s])}</small></h2><div class='grid'>"
                            + "".join(self.project_card(req, p, names, steps) for p in groups[s]) + "</div>")
        for s, label in (("gepauzeerd", "Gepauzeerd"), ("idee", "Idee"), ("archief", "Archief")):
            if groups[s]:
                body.append(f"<details class='fold'><summary>{label} <small>{len(groups[s])}</small></summary>"
                            f"<div class='grid'>" + "".join(self.project_card(req, p, names, steps) for p in groups[s])
                            + "</div></details>")
        return self.page(req, "Projecten", "".join(body), "overzicht")

    def view_project(self, req: Request, slug: str) -> Response:
        c = self.conn()
        p = c.execute("SELECT * FROM projects WHERE slug=?", (slug,)).fetchone()
        if not p:
            c.close()
            return Response(self.page(req, "Niet gevonden", "<div class='empty'>Project niet gevonden.</div>"),
                            "404 Not Found")
        extra = self.project_extra(c, p)
        step, pinned = service.next_step(c, p, self.today())
        step_row = None
        if step:
            step_row = c.execute("SELECT t.*, ? slug, ? projectnaam FROM tasks t WHERE t.id=?",
                                 (p["slug"], p["naam"], step["id"])).fetchone()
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
            f"<p class='crumb'><a href='/overzicht'>← Overzicht</a></p>"
            f"<div class='phead'><h1>{e(p['naam'])}</h1>"
            f"{status}</div>{wat}"
            f"<div class='mijlpaal-box'><span class='l'>Volgende mijlpaal</span>"
            f"<span>{e(p['mijlpaal'] or '—')}{mdate}</span></div>"
            + (f"<h2 class='sec'>Volgende stap <small>{'vastgezet' if pinned else 'automatisch gekozen; vastzetten via de taak'}"
               f"</small></h2><ul class='tasks'>{self.task_row(req, step_row, back)}</ul>" if step_row else "")
            + f"{chips}"
            f"{extra}"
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
        return Response(self.page(req, p["naam"], body, "overzicht", project=slug))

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
        t = c.execute("SELECT t.*, p.slug, p.naam projectnaam, p.volgende_taak FROM tasks t "
                      "JOIN projects p ON p.id=t.project_id WHERE t.id=?", (tid,)).fetchone()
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
            f"<div class='row'><label>Wacht tot <small>(verbergt de taak op Vandaag)</small>"
            f"<input type='date' name='wacht_tot' value='{e(t['wacht_tot'])}'></label>"
            f"<label>Of snel{sel('wacht_snel', [('', '—'), ('1', 'tot morgen'), ('7', 'een week')], '')}</label></div>"
            f"<label class='cb'><input type='checkbox' name='volgende' value='1'"
            f"{' checked' if t['volgende_taak'] == tid else ''}> Volgende stap van {e(t['projectnaam'])}</label>"
            f"<button class='btn'>Opslaan</button></form>"
            f"<p class='hint'>Aangemaakt {nl_date(t['aangemaakt'])}"
            f"{afgerond}</p>")
        return Response(self.page(req, t["titel"], body, "taken"))

    def view_applications(self, req: Request) -> str:
        c = self.conn()
        rows = c.execute("SELECT * FROM applications ORDER BY te_bevestigen DESC, opvolgen_op IS NULL, opvolgen_op, "
                         "sluitingsdatum IS NULL, sluitingsdatum, werkgever").fetchall()
        fun = service.funnel(c)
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
                if r["opvolgen_op"] and ph in ("verstuurd", "reactie", "gesprek"):
                    due = r["opvolgen_op"] <= today.isoformat()
                    sluit += (f"<span class='tag {'warn' if due else ''}'>"
                              f"{'opvolgen!' if due else 'opvolgen ' + nl_date(r['opvolgen_op'], today)}</span>")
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
                f"<div class='board'>{''.join(cols)}</div>"
                f"<h2 class='sec'>Trechter per spoor <small>hoeveel er ooit elke stap haalden</small></h2>"
                f"{self.funnel_table(fun)}")
        return self.page(req, "Sollicitaties", body, "sollicitaties")

    @staticmethod
    def funnel_table(fun: list[dict]) -> str:
        def cell(n, base):
            pct = f" <span class='muted'>{round(100 * n / base)}%</span>" if base and n else ""
            return f"<td class='num'>{n}{pct}</td>"
        rows = "".join(
            f"<tr><th scope='row'>{e(r['spoor'])}</th><td class='num'>{r['totaal']}</td>"
            f"<td class='num'>{r['verstuurd']}</td>{cell(r['reactie'], r['verstuurd'])}"
            f"{cell(r['gesprek'], r['verstuurd'])}{cell(r['aanbod'], r['verstuurd'])}</tr>" for r in fun)
        return (f"<div class='scroll'><table class='tbl'><thead><tr><th>Spoor</th><th class='num'>Totaal</th>"
                f"<th class='num'>Verstuurd</th><th class='num'>Reactie</th><th class='num'>Gesprek</th>"
                f"<th class='num'>Aanbod</th></tr></thead><tbody>{rows}</tbody></table></div>"
                f"<p class='hint'>Percentages ten opzichte van verstuurd. Verstuurd zet automatisch een "
                f"opvolgdatum; die verschijnt op Vandaag.</p>")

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
            f"<div class='row'>{inp('verstuurd_op', 'Verstuurd op', 'date')}{inp('opvolgen_op', 'Opvolgen op', 'date')}</div>"
            f"{inp('volgende_actie', 'Volgende actie')}{inp('contactpersoon', 'Contactpersoon')}"
            f"{inp('vacature_link', 'Link vacature')}{inp('brief_link', 'Brief (link of [[notitie]])')}"
            f"{inp('cv_bestand', 'CV-bestand')}"
            f"<label>Notities<textarea name='notities' rows='5'>{e(g('notities'))}</textarea></label>"
            f"<button class='btn'>Opslaan</button></form>")
        return Response(self.page(req, a["werkgever"] if a else "Nieuwe sollicitatie", body, "sollicitaties"))

    # ------------------------------------------------------------ project detail extras
    def project_extra(self, c, p) -> str:
        today = self.today()
        t = today.isoformat()
        start, end = service.month_bounds(today)
        q = lambda sql, *a: c.execute(sql, a).fetchone()[0]  # noqa: E731
        pid = p["id"]
        counts = {s: q("SELECT COUNT(*) FROM tasks WHERE project_id=? AND status=?", pid, s) for s in TASK_STATUS}
        late = q("SELECT COUNT(*) FROM tasks WHERE project_id=? AND status IN ('open','bezig','wacht') "
                 "AND deadline<?", pid, t)
        month_done = q("SELECT COUNT(*) FROM tasks WHERE project_id=? AND status='klaar' AND afgerond>=? "
                       "AND afgerond<?", pid, start, end)
        claude = q("SELECT COUNT(*) FROM tasks WHERE project_id=? AND eigenaar='Claude' AND "
                   "status IN ('open','bezig','wacht')", pid)
        open_total = counts["open"] + counts["bezig"] + counts["wacht"]
        done_pct = round(100 * counts["klaar"] / max(1, open_total + counts["klaar"]))

        def tile(n, label, cls=""):
            return f"<div class='tile {cls}'><div class='n'>{n}</div><div class='l'>{label}</div></div>"

        tiles = (tile(open_total, "open taken") + tile(counts["bezig"], "bezig")
                 + tile(counts["wacht"], "wacht") + tile(late, "te laat", "bad" if late else "")
                 + tile(counts["klaar"], f"klaar · {done_pct}%") + tile(month_done, "afgerond deze maand"))
        owner = (f"<p class='hint'>Van de open taken: {open_total - claude} voor Pascal, {claude} voor Claude.</p>")
        # metrics: latest value per source/key with change vs. 7+ days earlier
        rows = c.execute(
            "SELECT bron, sleutel, waarde, datum, opgehaald FROM metrics m WHERE project=? AND datum="
            "(SELECT MAX(datum) FROM metrics WHERE project=m.project AND bron=m.bron AND sleutel=m.sleutel) "
            "ORDER BY bron, sleutel", (p["slug"],)).fetchall()
        if rows:
            items = []
            for r in rows:
                prev = c.execute("SELECT waarde FROM metrics WHERE project=? AND bron=? AND sleutel=? AND datum<=? "
                                 "ORDER BY datum DESC LIMIT 1",
                                 (p["slug"], r["bron"], r["sleutel"],
                                  (dt.date.fromisoformat(r["datum"]) - dt.timedelta(days=7)).isoformat())).fetchone()
                delta = ""
                if prev and prev["waarde"] is not None and r["waarde"] is not None:
                    d = r["waarde"] - prev["waarde"]
                    delta = f"<span class='{'up' if d > 0 else 'down' if d < 0 else ''}'>{'+' if d > 0 else ''}{nl_num(d)} t.o.v. week ervoor</span>"
                items.append(f"<div class='tile'><div class='n'>{nl_num(r['waarde'])}</div>"
                             f"<div class='l'>{e(r['sleutel'])}</div><div class='s'>{delta} {e(r['bron'])} · "
                             f"{nl_date(r['datum'], today)}</div></div>")
            metrics = f"<div class='tiles'>{''.join(items)}</div>"
        else:
            metrics = ("<div class='empty small'>Nog niet gekoppeld. Live koppelingen (Search Console, WordPress, "
                       "YouTube, …) komen in fase 5; dan verschijnen hier de cijfers met trend.</div>")
        pipeline = ""
        if p["slug"] == "sollicitaties":
            ph = dict(c.execute("SELECT fase, COUNT(*) FROM applications GROUP BY fase").fetchall())
            pipeline = ("<h2 class='sec'>Sollicitatiepijplijn</h2><div class='chips'>" + "".join(
                f"<a class='chip' href='/sollicitaties'>{PHASE_LABEL[f]} <b>&nbsp;{ph.get(f, 0)}</b></a>"
                for f in PHASES) + "</div>")
        events = c.execute(
            "SELECT ev.tijd, ev.soort, ev.details, t.id tid, t.titel FROM events ev JOIN tasks t ON t.id=ev.object_id "
            "WHERE ev.soort IN ('task_status','task_created') AND t.project_id=? "
            "UNION ALL SELECT ev.tijd, ev.soort, ev.details, NULL, NULL FROM events ev "
            "WHERE ev.soort='project_status' AND json_extract(ev.details,'$.project')=? "
            "ORDER BY 1 DESC LIMIT 8", (pid, p["slug"])).fetchall()
        acts = []
        for ev in events:
            d = json.loads(ev["details"] or "{}")
            if ev["soort"] == "task_status":
                txt = f"{e(ev['titel'])}: {e(d.get('van'))} → <b>{e(d.get('naar'))}</b>"
            elif ev["soort"] == "task_created":
                txt = f"Nieuwe taak: {e(ev['titel'])} <span class='muted'>({e(d.get('bron'))})</span>"
            else:
                txt = f"Projectstatus → <b>{e(d.get('naar'))}</b>"
            acts.append(f"<li><span class='when'>{nl_date(ev['tijd'], today)}</span><span>{txt}</span></li>")
        activity = (f"<h2 class='sec'>Recente activiteit</h2><ul class='log'>{''.join(acts)}</ul>" if acts else "")
        return (f"<h2 class='sec'>Stand</h2><div class='tiles six'>{tiles}</div>{owner}"
                f"<h2 class='sec'>Cijfers</h2>{metrics}{pipeline}{activity}")

    # ------------------------------------------------------------ overview
    def month_series(self, c, today: dt.date, n: int = 6) -> list[dict]:
        out = []
        first = today.replace(day=1)
        for i in range(n - 1, -1, -1):
            y, m = first.year, first.month - i
            while m < 1:
                m += 12
                y -= 1
            start, end = service.month_bounds(dt.date(y, m, 1))
            out.append({
                "label": MONTHS_NL[m - 1][:3], "jaar": y,
                "afgerond": c.execute("SELECT COUNT(*) FROM tasks WHERE status='klaar' AND afgerond>=? AND afgerond<?",
                                      (start, end)).fetchone()[0],
                "nieuw": c.execute("SELECT COUNT(*) FROM tasks WHERE bron IN ('dashboard','inbox') AND aangemaakt>=? "
                                   "AND aangemaakt<?", (start, end)).fetchone()[0],
            })
        return out

    @staticmethod
    def month_chart(series: list[dict]) -> str:
        """Paired bars per month: afgerond vs nieuw. SVG for the bars, HTML for the text."""
        top = max([1] + [max(s["afgerond"], s["nieuw"]) for s in series])
        w, h, n = 600, 140, len(series)
        slot = w / n
        bw = min(28, slot / 3)
        bars = []
        for i, s in enumerate(series):
            x0 = i * slot + slot / 2 - bw - 1
            for j, key in enumerate(("afgerond", "nieuw")):
                v = s[key]
                bh = max(2, h * v / top) if v else 0
                x = x0 + j * (bw + 2)
                if bh:
                    bars.append(f"<path class='b{j}' d='M{x:.1f},{h} V{h - bh + 4:.1f} q0,-4 4,-4 h{bw - 8:.1f} "
                                f"q4,0 4,4 V{h} Z'><title>{s['label']} {s['jaar']}: {v} {key}</title></path>")
                bars.append(f"<rect class='hit' x='{x:.1f}' y='0' width='{bw:.1f}' height='{h}'>"
                            f"<title>{s['label']} {s['jaar']}: {v} {key}</title></rect>")
        grid = "".join(f"<line x1='0' x2='{w}' y1='{h * k / 4:.0f}' y2='{h * k / 4:.0f}'/>" for k in range(4))
        labels = "".join(f"<div><b>{s['label']}</b><span>{s['afgerond']} · {s['nieuw']}</span></div>" for s in series)
        table = "".join(f"<tr><td>{s['label']} {s['jaar']}</td><td class='num'>{s['afgerond']}</td>"
                        f"<td class='num'>{s['nieuw']}</td></tr>" for s in series)
        return (f"<div class='chartbox'><div class='legend'><span class='k0'>Afgerond</span>"
                f"<span class='k1'>Nieuw aangemaakt</span><span class='muted'>hoogste: {top}</span></div>"
                f"<svg class='chart' viewBox='0 0 {w} {h}' preserveAspectRatio='none' role='img' "
                f"aria-label='Taken afgerond en nieuw per maand'><g class='grid'>{grid}</g>{''.join(bars)}"
                f"<line class='base' x1='0' x2='{w}' y1='{h}' y2='{h}'/></svg>"
                f"<div class='xlabels'>{labels}</div>"
                f"<details class='astable'><summary>Als tabel</summary><table class='tbl'><tr><th>Maand</th>"
                f"<th class='num'>Afgerond</th><th class='num'>Nieuw</th></tr>{table}</table></details></div>")

    def view_overview(self, req: Request) -> str:
        c = self.conn()
        today = self.today()
        t = today.isoformat()
        q = lambda sql, *a: c.execute(sql, a).fetchone()[0]  # noqa: E731
        rows = c.execute(
            "SELECT p.*, "
            "COALESCE(SUM(t.status='open'),0) n_open, COALESCE(SUM(t.status='bezig'),0) n_bezig, "
            "COALESCE(SUM(t.status='wacht'),0) n_wacht, COALESCE(SUM(t.status='klaar'),0) n_klaar, "
            "COALESCE(SUM(t.status IN ('open','bezig','wacht') AND t.deadline<?),0) n_laat, "
            "COALESCE(SUM(t.status IN ('open','bezig','wacht') AND t.eigenaar='Claude'),0) n_claude, "
            "MIN(CASE WHEN t.status IN ('open','bezig','wacht') THEN t.deadline END) volgende "
            "FROM projects p LEFT JOIN tasks t ON t.project_id=p.id GROUP BY p.id", (t,)).fetchall()
        order = {s: i for i, s in enumerate(PROJECT_STATUS)}
        rows = sorted(rows, key=lambda r: (order[r["status"]], r["volgorde"], r["naam"]))
        start, end = service.month_bounds(today)
        stats = self.month_stats(c, today)
        series = self.month_series(c, today)
        apps = dict(c.execute("SELECT fase, COUNT(*) FROM applications GROUP BY fase").fetchall())
        unconfirmed = q("SELECT COUNT(*) FROM applications WHERE te_bevestigen=1")
        pending = q("SELECT COUNT(*) FROM inbox WHERE status='open'")
        signals = self.signals_html(req, c, "/overzicht")
        settings = {k: db.setting(c, k, d) for k, d in (("max_focus", "3"), ("stil_na_dagen", "14"),
                                                       ("opvolg_dagen", "7"))}
        c.close()

        tot = {k: sum(r[k] for r in rows) for k in ("n_open", "n_bezig", "n_wacht", "n_klaar", "n_laat", "n_claude")}
        open_all = tot["n_open"] + tot["n_bezig"] + tot["n_wacht"]
        focus = sum(r["status"] == "focus" for r in rows)
        actief = sum(r["status"] == "actief" for r in rows)
        running = sum(apps.get(f, 0) for f in ("verstuurd", "reactie", "gesprek"))

        def tile(n, label, sub="", cls="", href=None):
            inner = (f"<div class='n'>{n}</div><div class='l'>{label}</div>"
                     f"{f'<div class=s>{sub}</div>' if sub else ''}")
            return f"<a class='tile {cls}' href='{href}'>{inner}</a>" if href else f"<div class='tile {cls}'>{inner}</div>"

        tiles = (tile(focus + actief, "lopende projecten", f"{focus} focus · {actief} actief")
                 + tile(open_all, "open taken", f"{tot['n_bezig']} bezig · {tot['n_claude']} voor Claude", href="/taken")
                 + tile(tot["n_laat"], "te laat", "deadline verstreken", "bad" if tot["n_laat"] else "")
                 + tile(stats["afgerond"], f"afgerond in {MONTHS_NL[today.month - 1]}", f"{stats['nieuw']} nieuw erbij")
                 + tile(running, "sollicitaties lopend", f"{stats['gesprekken']} gesprek(ken) deze maand",
                        href="/sollicitaties")
                 + tile(pending, "voorstellen in inbox", "van Claude in de chat", "acc" if pending else "",
                        href="/inbox"))

        def row(r):
            open_n = r["n_open"] + r["n_bezig"] + r["n_wacht"]
            total = open_n + r["n_klaar"]
            prog = (f"<progress max='{total}' value='{r['n_klaar']}'></progress>"
                    f"<span class='muted'>{round(100 * r['n_klaar'] / total)}%</span>") if total else ""
            nxt = ""
            if r["volgende"]:
                nxt = f"<span class='{'late' if r['volgende'] < t else ''}'>{nl_date(r['volgende'], today)}</span>"
            muted = " class='dim'" if r["status"] in ("gepauzeerd", "idee", "archief") else ""
            return (f"<tr{muted}><th scope='row'><a href='/project/{e(r['slug'])}'>{e(r['naam'])}</a></th>"
                    f"<td class='st'>{self.status_form(req, '/project/%s/status' % r['slug'], 'status', PROJECT_STATUS, r['status'], '/overzicht', cls='pill')}</td>"
                    f"<td class='num' data-l='open'>{open_n or ''}</td><td class='num' data-l='bezig'>{r['n_bezig'] or ''}</td>"
                    f"<td class='num {'late' if r['n_laat'] else ''}' data-l='te laat'>{r['n_laat'] or ''}</td>"
                    f"<td class='num' data-l='klaar'>{r['n_klaar'] or ''}</td><td class='prog'>{prog}</td>"
                    f"<td data-l='deadline'>{nxt}</td><td class='muted' data-l='actief'>{nl_date(r['laatste_activiteit'], today)}</td></tr>")

        table = (f"<div class='scroll'><table class='tbl overview'><thead><tr><th>Project</th><th>Status</th>"
                 f"<th class='num'>Open</th><th class='num'>Bezig</th><th class='num'>Te laat</th>"
                 f"<th class='num'>Klaar</th><th>Voortgang</th><th>Volgende deadline</th><th>Activiteit</th></tr>"
                 f"</thead><tbody>{''.join(row(r) for r in rows)}</tbody><tfoot><tr><th>Totaal</th><td></td>"
                 f"<td class='num' data-l='open'>{open_all}</td><td class='num' data-l='bezig'>{tot['n_bezig']}</td>"
                 f"<td class='num' data-l='te laat'>{tot['n_laat']}</td><td class='num' data-l='klaar'>{tot['n_klaar']}</td>"
                 f"<td colspan='3'></td></tr></tfoot></table></div>")
        app_chips = "".join(f"<a class='chip' href='/sollicitaties'>{PHASE_LABEL[f]}&nbsp;<b>{apps.get(f, 0)}</b></a>"
                            for f in PHASES)
        def setting_form(key, label):
            return (f"<form method='post' action='/instelling' class='setting'>{self.csrf_field(req)}"
                    f"<input type='hidden' name='naam' value='{key}'><input type='hidden' name='terug' value='/overzicht'>"
                    f"<label>{label}<input type='number' name='waarde' min='1' max='99' value='{e(settings[key])}'></label>"
                    f"<button class='btn small ghost'>Opslaan</button></form>")

        settings_html = ("<details class='fold'><summary>Instellingen</summary><div class='settings'>"
                         + setting_form("max_focus", "Maximaal aantal focusprojecten")
                         + setting_form("stil_na_dagen", "Project heet stil na (dagen)")
                         + setting_form("opvolg_dagen", "Sollicitatie opvolgen na (dagen)") + "</div></details>")
        body = (f"<div class='phead'><h1>Overzicht</h1><a class='btn small ghost' href='/week'>Weekoverzicht</a></div>"
                f"{signals}<div class='tiles six'>{tiles}</div>"
                f"<h2 class='sec'>Taken per maand <small>afgerond tegenover nieuw</small></h2>{self.month_chart(series)}"
                f"<div class='phead'><h2 class='sec'>Alle projecten <small>{len(rows)}</small></h2>"
                f"<div class='chips'><span class='chip on'>Tabel</span><a class='chip' href='/projecten'>Kaarten</a></div></div>"
                f"{table}"
                f"<h2 class='sec'>Sollicitaties <small>{sum(apps.values())} totaal"
                f"{f' · {unconfirmed} te bevestigen' if unconfirmed else ''}</small></h2><div class='chips'>{app_chips}</div>"
                f"{settings_html}")
        return self.page(req, "Overzicht", body, "overzicht")

    # ------------------------------------------------------------ inbox
    @staticmethod
    def _result(it) -> str:
        return " <span class='muted'>(%s)</span>" % e(it["resultaat"]) if it["resultaat"] else ""

    def view_inbox(self, req: Request) -> str:
        c = self.conn()
        today = self.today()
        open_items = c.execute("SELECT * FROM inbox WHERE status='open' ORDER BY id").fetchall()
        auto = db.setting(c, "inbox_auto_veilig", "0") == "1"
        done = c.execute("SELECT * FROM inbox WHERE status!='open' ORDER BY verwerkt DESC, id DESC LIMIT 20").fetchall()
        rows_open = []
        for it in open_items:
            desc = service.describe(c, it)
            note = it["soort"] == "notitie"
            rows_open.append(
                f"<li class='prop'><div class='ptext'><b>{e(desc)}</b><span class='muted small'>"
                f"{e(it['tekst'])} · {e(it['bron'])} · {nl_date(it['aangemaakt'], today)}</span></div>"
                f"<div class='pbtns'><form method='post' action='/inbox/{it['id']}/ja'>{self.csrf_field(req)}"
                f"<button class='btn small'>{'Gelezen' if note else 'Doorvoeren'}</button></form>"
                f"<form method='post' action='/inbox/{it['id']}/nee'>{self.csrf_field(req)}"
                f"<button class='btn small ghost'>Afwijzen</button></form></div></li>")
        rows_done = "".join(
            f"<li><span class='when'>{nl_date(it['verwerkt'], today)}</span><span><span class='tag "
            f"{'acc' if it['status'] == 'doorgevoerd' else 'late' if it['status'] == 'mislukt' else ''}'>"
            f"{e(it['status'])}</span> {e(service.describe(c, it))}"
            f"{self._result(it)}</span></li>"
            for it in done)
        c.close()
        added = req.query.get("regels")
        all_btn = (f"<form method='post' action='/inbox/alles'>{self.csrf_field(req)}"
                   f"<button class='btn small'>Alles doorvoeren ({len(open_items)})</button></form>"
                   if len(open_items) > 1 else "")
        body = (f"<div class='phead'><h1>Inbox</h1>{all_btn}</div>"
                f"<p class='hint'>Voorstellen van Claude in de chat (via de vaultnotitie <i>Dashboard — Inbox</i>) "
                f"of hieronder ingevoerd. Niets verandert zonder jouw klik.</p>"
                + (f"<p class='ok'>{e(added)} regel(s) toegevoegd.</p>" if added else "")
                + (f"<ul class='props'>{''.join(rows_open)}</ul>" if rows_open
                   else "<div class='empty'>Geen voorstellen. Alles is verwerkt.</div>")
                + f"<details class='fold add'><summary>+ Opdrachten invoeren</summary>"
                  f"<form method='post' action='/inbox/nieuw' class='stack'>{self.csrf_field(req)}"
                  f"<label>Eén opdracht per regel<textarea name='regels' rows='5' placeholder='klaar #12&#10;"
                  f"nieuw klaarkit: Productfoto&#39;s maken | deadline 20 dec | eigenaar Claude&#10;"
                  f"sollicitatie Garage TDI: verstuurd'></textarea></label>"
                  f"<button class='btn'>Toevoegen aan inbox</button></form>"
                  f"<p class='hint'>Opdrachten: <code>klaar #id</code>, <code>status #id bezig</code>, "
                  f"<code>deadline #id 5 jan</code>, <code>eigenaar #id Claude</code>, "
                  f"<code>nieuw project: titel | deadline … | eigenaar … | blok …</code>, "
                  f"<code>project naam gepauzeerd</code>, <code>mijlpaal project: tekst</code>, "
                  f"<code>sollicitatie Werkgever: verstuurd</code>, <code>sollicitatie nieuw: Werkgever | Functie | Plaats</code>. "
                  f"Andere tekst wordt een notitie.</p></details>"
                + f"<form method='post' action='/instelling' class='autoset'>{self.csrf_field(req)}"
                  f"<input type='hidden' name='naam' value='inbox_auto_veilig'><input type='hidden' name='terug' value='/inbox'>"
                  f"<input type='hidden' name='waarde' value='{'0' if auto else '1'}'>"
                  f"<span><b>Veilige opdrachten automatisch doorvoeren: {'aan' if auto else 'uit'}</b>"
                  f"<span class='muted small'>Afvinken, op bezig zetten, nieuwe taken, wachten en opvolgdatums van Claude "
                  f"gaan dan direct door. Schrappen, projectstatus en sollicitatiefases wachten altijd op jou.</span></span>"
                  f"<button class='btn small {'ghost' if auto else ''}'>{'Uitzetten' if auto else 'Aanzetten'}</button></form>"
                + (f"<h2 class='sec'>Verwerkt</h2><ul class='log'>{rows_done}</ul>" if rows_done else ""))
        return self.page(req, "Inbox", body, "inbox")

    # ------------------------------------------------------------ week / search / quick add
    def view_week(self, req: Request) -> str:
        try:
            offset = max(-52, min(0, int(req.query.get("w", "0"))))
        except ValueError:
            offset = 0
        day = self.today() + dt.timedelta(weeks=offset)
        c = self.conn()
        w = service.week_data(c, day)
        c.close()
        today = self.today()
        done_by_project: dict[str, list] = {}
        for t in w["afgerond"]:
            done_by_project.setdefault(t["project"], []).append(t)
        done_html = "".join(
            f"<h3 class='sub'>{e(proj)} <small>{len(ts)}</small></h3><ul class='log'>"
            + "".join(f"<li><span class='when'>{nl_date(t['afgerond'], today)}</span><span>{e(t['titel'])}"
                      f"{CLAUDE_TAG if t['eigenaar'] == 'Claude' else ''}</span></li>"
                      for t in ts) + "</ul>" for proj, ts in done_by_project.items())
        late_html = "".join(f"<li><span class='when late'>{nl_date(t['deadline'], today)}</span>"
                            f"<a href='/taak/{t['id']}'>{e(t['titel'])}</a> <span class='muted'>· {e(t['project'])}</span></li>"
                            for t in w["te_laat"])
        apps_html = "".join(f"<li><span class='when'>{nl_date(a['tijd'], today)}</span><span>{e(a['werkgever'])} → "
                            f"<b>{e(PHASE_LABEL.get(a['naar'], a['naar']))}</b></span></li>" for a in w["sollicitaties"])

        def tile(n, label, cls=""):
            return f"<div class='tile {cls}'><div class='n'>{n}</div><div class='l'>{label}</div></div>"

        tiles = (tile(len(w["afgerond"]), "afgerond") + tile(w["nieuw"], "nieuw erbij")
                 + tile(len(w["te_laat"]), "te laat", "bad" if w["te_laat"] else "")
                 + tile(len(w["sollicitaties"]), "sollicitatiestappen"))
        nav = (f"<div class='chips'><a class='chip' href='/week?w={offset - 1}'>← Vorige week</a>"
               + (f"<a class='chip' href='/week?w={offset + 1}'>Volgende week →</a>" if offset < 0 else "")
               + (f"<a class='chip' href='/week'>Deze week</a>" if offset < 0 else "") + "</div>")
        body = (f"<h1>Week {w['week']} <small>{nl_date(w['start'], today)} – {nl_date(w['eind'], today)}</small></h1>"
                f"{nav}<div class='tiles'>{tiles}</div>"
                f"<h2 class='sec'>Projecten</h2><p>Actief: {e(', '.join(w['actief']) or 'geen')}</p>"
                + (f"<p class='warnc'>Stil: {e(', '.join(w['stil']))}</p>" if w["stil"] else "")
                + f"<h2 class='sec'>Afgerond</h2>" + (done_html or "<div class='empty small'>Nog niets afgerond deze week.</div>")
                + (f"<h2 class='sec'>Te laat</h2><ul class='log'>{late_html}</ul>" if late_html else "")
                + (f"<h2 class='sec'>Sollicitaties</h2><ul class='log'>{apps_html}</ul>" if apps_html else "")
                + "<p class='hint'>Dit overzicht staat na elke sync ook in de vault als "
                  f"<i>Dashboard — Week {w['week']} ({w['jaar']})</i>.</p>")
        return self.page(req, f"Week {w['week']}", body, "overzicht")

    def view_search(self, req: Request) -> str:
        q = (req.query.get("q") or "").strip()[:100]
        results = ""
        if q:
            like = f"%{q}%"
            c = self.conn()
            tasks = c.execute(
                "SELECT t.*, p.slug, p.naam projectnaam FROM tasks t JOIN projects p ON p.id=t.project_id "
                "WHERE t.titel LIKE ? OR t.beschrijving LIKE ? OR t.blok LIKE ? "
                "ORDER BY t.status IN ('klaar','geschrapt'), t.deadline IS NULL, t.deadline LIMIT 60",
                (like, like, like)).fetchall()
            apps = c.execute("SELECT * FROM applications WHERE werkgever LIKE ? OR functie LIKE ? OR notities LIKE ? "
                             "OR plaats LIKE ? LIMIT 30", (like, like, like, like)).fetchall()
            projs = c.execute("SELECT * FROM projects WHERE naam LIKE ? OR wat LIKE ? OR slug LIKE ?",
                              (like, like, like)).fetchall()
            c.close()
            back = "/zoek?q=" + quote(q)
            parts = []
            if projs:
                parts.append("<h2 class='sec'>Projecten</h2><div class='chips'>" + "".join(
                    f"<a class='chip' href='/project/{e(p['slug'])}'>{e(p['naam'])}</a>" for p in projs) + "</div>")
            if tasks:
                parts.append(f"<h2 class='sec'>Taken <small>{len(tasks)}</small></h2><ul class='tasks'>"
                             + "".join(self.task_row(req, t, back, True) for t in tasks) + "</ul>")
            if apps:
                parts.append("<h2 class='sec'>Sollicitaties</h2><ul class='log'>" + "".join(
                    f"<li><span class='when'>{e(PHASE_LABEL[a['fase']])}</span><a href='/sollicitatie/{a['id']}'>"
                    f"{e(a['werkgever'])}</a> <span class='muted'>{e(a['functie'] or '')}</span></li>" for a in apps)
                    + "</ul>")
            results = "".join(parts) or "<div class='empty'>Niets gevonden.</div>"
        body = (f"<h1>Zoeken</h1><form method='get' action='/zoek' class='searchform'>"
                f"<input type='search' name='q' value='{e(q)}' placeholder='Taak, project of werkgever' autofocus "
                f"aria-label='Zoekterm'><button class='btn'>Zoek</button></form>{results}")
        return self.page(req, "Zoeken", body)

    def view_quick(self, req: Request) -> str:
        c = self.conn()
        projects = c.execute("SELECT slug, naam, status FROM projects WHERE status IN ('focus','actief') "
                             "ORDER BY volgorde").fetchall()
        c.close()
        current = req.query.get("p") or ""
        back = safe_back(req.query.get("terug"), "/")
        opts = "<option value=''>— uit de tekst ('project: …') —</option>" + "".join(
            f"<option value='{e(p['slug'])}'{' selected' if p['slug'] == current else ''}>{e(p['naam'])}</option>"
            for p in projects)
        err = ("<p class='warnc'>Geen project gevonden. Kies er een, of begin met de projectnaam en een "
               "dubbele punt.</p>" if req.query.get("fout") else "")
        body = (f"<p class='crumb'><a href='{e(back)}'>← Terug</a></p><h1>Snel toevoegen</h1>{err}"
                f"<form method='post' action='/snel' class='stack'>{self.csrf_field(req)}"
                f"<input type='hidden' name='terug' value='{e(back)}'>"
                f"<label>Taak<input name='wat' value='{e(req.query.get('wat'))}' required autofocus maxlength='300' "
                f"placeholder='klaarkit: FAQ schrijven 20 dec @claude'></label>"
                f"<label>Project<select name='project'>{opts}</select></label>"
                f"<label class='cb'><input type='checkbox' name='top' value='1'> In top 3 van vandaag</label>"
                f"<button class='btn'>Toevoegen</button></form>"
                f"<p class='hint'>Begin met <code>project:</code> om een project te kiezen. Een datum (<code>20 dec</code>) "
                f"wordt de deadline, <code>@claude</code> maakt Claude eigenaar, <code>!</code> geeft hoge prioriteit.</p>")
        return self.page(req, "Snel toevoegen", body)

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
            if p == "/inbox/nieuw":
                n = service.receive(c, (f.get("regels") or "").splitlines(), "dashboard", self.today())
                return redirect("/inbox" + (f"?regels={n}" if n else ""))
            if p == "/inbox/alles":
                for r in c.execute("SELECT id FROM inbox WHERE status='open' ORDER BY id").fetchall():
                    service.process(c, r["id"], True)
                return redirect("/inbox")
            if parts[0] == "inbox" and len(parts) == 3 and parts[1].isdigit() and parts[2] in ("ja", "nee"):
                service.process(c, int(parts[1]), parts[2] == "ja")
                return redirect("/inbox")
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
                tid = int(parts[1])
                old = c.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
                self.set_task_status(c, tid, f.get("status"))
                if old and old["status"] != f.get("status") and not f.get("stil"):
                    return redirect(add_query(back, "ongedaan", f"{tid}-{old['status']}"))
                return redirect(back)
            if parts[0] == "taak" and len(parts) == 3 and parts[2] == "top" and parts[1].isdigit():
                tid, t = int(parts[1]), self.today().isoformat()
                cur = c.execute("SELECT top_datum FROM tasks WHERE id=?", (tid,)).fetchone()
                if cur and cur["top_datum"] == t:
                    c.execute("UPDATE tasks SET top_datum=NULL WHERE id=?", (tid,))
                elif cur:
                    n = c.execute("SELECT COUNT(*) FROM tasks WHERE top_datum=? AND status IN ('open','bezig','wacht')",
                                  (t,)).fetchone()[0]
                    if n >= 3:
                        return redirect(add_query(back, "top", "vol"))
                    c.execute("UPDATE tasks SET top_datum=?, wacht_tot=NULL WHERE id=?", (t, tid))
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
                wacht = f.get("wacht_tot") or None
                if f.get("wacht_snel") in ("1", "7"):
                    wacht = (self.today() + dt.timedelta(days=int(f["wacht_snel"]))).isoformat()
                c.execute("UPDATE tasks SET wacht_tot=? WHERE id=?", (wacht, tid))
                proj_id = c.execute("SELECT project_id FROM tasks WHERE id=?", (tid,)).fetchone()[0]
                if f.get("volgende") == "1":
                    c.execute("UPDATE projects SET volgende_taak=? WHERE id=?", (tid, proj_id))
                else:
                    c.execute("UPDATE projects SET volgende_taak=NULL WHERE volgende_taak=?", (tid,))
                self.set_task_status(c, tid, f.get("status"))
                return redirect(back)
            if parts[0] == "sollicitatie" and len(parts) == 3 and parts[2] == "opvolgen" and parts[1].isdigit():
                days = int(f.get("dagen")) if (f.get("dagen") or "").isdigit() else 7
                aid = int(parts[1])
                c.execute("UPDATE applications SET opvolgen_op=?, bijgewerkt=datetime('now','localtime') WHERE id=?",
                          ((self.today() + dt.timedelta(days=days)).isoformat(), aid))
                self.log(c, "application_followup", aid, {"volgende_over_dagen": days})
                return redirect(safe_back(f.get("terug"), "/"))
            if parts[0] == "project" and len(parts) == 3 and parts[2] == "stil-negeren":
                db.set_setting(c, f"stil_negeren:{parts[1]}", (self.today() + dt.timedelta(days=14)).isoformat())
                return redirect(back)
            if p == "/instelling":
                key, val = f.get("naam"), (f.get("waarde") or "").strip()
                allowed = {"inbox_auto_veilig": ("0", "1"), "max_focus": None, "opvolg_dagen": None,
                           "stil_na_dagen": None}
                if key in allowed and (val in allowed[key] if allowed[key] else val.isdigit() and 0 < int(val) < 100):
                    db.set_setting(c, key, val)
                return redirect(back)
            if p == "/snel":
                data = service.parse_quick(f.get("wat") or "", self.today(), c, f.get("project") or None)
                if not data:
                    return redirect("/snel?fout=1&terug=" + quote(back)
                                    + ("&p=" + quote(f.get("project")) if f.get("project") else "")
                                    + "&wat=" + quote(f.get("wat") or ""))
                cur = c.execute(
                    "INSERT INTO tasks (project_id, titel, deadline, eigenaar, prioriteit, top_datum, bron) "
                    "VALUES (?,?,?,?,?,?,'dashboard')",
                    (data["project_id"], data["titel"][:300], data["deadline"], data["eigenaar"], data["prioriteit"],
                     self.today().isoformat() if f.get("top") == "1" else None))
                self.log(c, "task_created", cur.lastrowid, {"bron": "dashboard"})
                return redirect(add_query(back, "toegevoegd", cur.lastrowid))
            if parts[0] == "sollicitatie" and len(parts) == 3 and parts[2] == "fase" and parts[1].isdigit():
                self.set_phase(c, int(parts[1]), f.get("fase"))
                return redirect(back)
            if parts[0] == "sollicitatie" and len(parts) == 2:
                vals = {k: (f.get(k) or "").strip() or None for k in (
                    "werkgever", "functie", "plaats", "sluitingsdatum", "volgende_actie", "contactpersoon",
                    "verstuurd_op", "opvolgen_op",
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
        if status in TASK_STATUS:
            service.set_task_status(c, tid, status)


    def set_phase(self, c, aid: int, fase: str | None) -> None:
        if fase in PHASES:
            service.set_phase(c, aid, fase)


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
        if p in ("/api/sync", "/api/import") and req.method == "POST":
            data = json.loads(req.body.decode("utf-8"))
            c = self.conn()
            try:
                result = service.sync(c, data, self.today())
            finally:
                c.close()
            return Response(json.dumps(result, ensure_ascii=False), ctype="application/json; charset=utf-8")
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
