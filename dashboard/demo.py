"""Static, clickable HTML demo of the dashboard with example data.

Renders every screen through the real WSGI app, rewrites links to files and swaps
app.js for demo.js (nothing is saved; a toast explains that).
"""
from __future__ import annotations

import datetime as dt
import io
import re
import shutil
import tempfile
from pathlib import Path

from . import db, importer, seed, service
from .web import STATIC, App

DEMO_TASKS = [
    # project, blok, titel, deadline (days from today or None), status, eigenaar
    ("ownstack", "Blok 1 — AdSense", "Privacy- en cookieverklaring nalopen", -2, "open", "Pascal"),
    ("ownstack", "Blok 1 — AdSense", "Tien dunne artikelen uitbreiden of samenvoegen", 9, "bezig", "Claude"),
    ("ownstack", "Blok 1 — AdSense", "AdSense-heraanvraag indienen", 23, "open", "Pascal"),
    ("ownstack", "Blok 2 — Techniek", "Core Web Vitals mobiel verbeteren", None, "open", "Claude"),
    ("ownstack", "Blok 2 — Techniek", "Search Console-fouten bij indexering oplossen", 5, "open", "Pascal"),
    ("ownstack", "Blok 3 — Engelse versie", "Polylang: menu en footer vertalen", None, "open", "Claude"),
    ("ownstack", "Blok 4 — Socials", "Bluesky: wekelijks één homelab-tip posten", None, "wacht", "Pascal"),
    ("klaarkit", "Verkoop", "Kiezen: Payhip of WooCommerce + Mollie", 3, "open", "Pascal"),
    ("klaarkit", "Verkoop", "Productpagina's schrijven voor drie kits", 12, "open", "Claude"),
    ("klaarkit", "Verkoop", "Verkoop openzetten", 23, "open", "Pascal"),
    ("klaarkit", "Site", "Voorwaarden en retourbeleid", 10, "open", "Claude"),
    ("klaarkit", "Wachtlijst", "Mailtool kiezen (MailerLite of Brevo)", 7, "open", "Pascal"),
    ("edel-dsign", "Intake", "Logo's en foto's van belettering ophalen", 4, "open", "Pascal"),
    ("edel-dsign", "Intake", "Sitemap en paginateksten voorstellen", None, "open", "Claude"),
    ("edel-dsign", "Bouw", "Domein en hosting regelen", None, "open", "Pascal"),
    ("talecartridge", "Launch Mirewick", "Itch.io-pagina en screenshots klaarzetten", 2, "bezig", "Pascal"),
    ("talecartridge", "Launch Mirewick", "Aankondiging voor Patreon schrijven", 3, "open", "Claude"),
    ("talecartridge", "Analytics", "Search Console koppelen", None, "open", "Pascal"),
    ("boreas-lumen", "Onderneming", "KvK-inschrijving afronden", 18, "open", "Pascal"),
    ("boreas-lumen", "Site", "Over-pagina herschrijven", None, "open", "Claude"),
    ("youtube", "The Lorekeeper", "Script 'Why Wizards Started Hiding'", 8, "open", "Claude"),
    ("youtube", "The Lorekeeper", "Thumbnailstijl vastleggen", None, "open", "Pascal"),
]
DEMO_DONE = [
    ("ownstack", "Blok 1 — AdSense", "Cookiebanner plaatsen", -6),
    ("ownstack", "Blok 2 — Techniek", "Sitemap opnieuw indienen", -4),
    ("klaarkit", "Site", "Logo en kleuren vastgelegd", -8),
    ("talecartridge", "Launch Mirewick", "The Lantern Ferry gratis gezet", -10),
    ("edel-dsign", "Intake", "Intakegesprek met zus", -9),
]
DEMO_APPS = [  # fictitious examples so the board shows the flow
    dict(werkgever="Voorbeeld Media BV", functie="SEA-specialist", plaats="Groningen",
         spoor="marketing/SEA", fase="gesprek", volgende_actie="Gesprek voorbereiden"),
    dict(werkgever="Voorbeeld Installatietechniek", functie="Servicemonteur", plaats="Assen",
         spoor="techniek/handwerk", fase="verstuurd", volgende_actie="Nabellen"),
    dict(werkgever="Voorbeeld Webshop", functie="E-commerce marketeer", plaats="Zwolle",
         spoor="marketing/SEA", fase="reactie", volgende_actie="Datum voor gesprek doorgeven"),
    dict(werkgever="Voorbeeld Logistiek", functie="Planner", plaats="Meppel",
         spoor="overig", fase="afgewezen"),
]

SEARCH_META = ("<meta name='claude:search' content='Klikbare demo van een persoonlijk projectdashboard in een "
               "donker thema met cyaan accent. Toont focuscijfers, deadlines, projectkaarten met status, "
               "takenlijsten per blok en een kanbanbord voor sollicitaties. Ook bekend als takenbord, "
               "projectoverzicht of persoonlijk PMS.'>")
PAGE_RE = re.compile(r"""(href|action|src)=(['"])(/[^'"]*)\2""")
DEMO_JS = """
document.documentElement.classList.add('js');
function toast(msg){var t=document.getElementById('toast');if(!t){t=document.createElement('div');t.id='toast';
document.body.appendChild(t);}t.textContent=msg;t.className='show';clearTimeout(t._h);t._h=setTimeout(function(){t.className='';},2200);}
document.addEventListener('submit',function(ev){ev.preventDefault();var b=ev.target.querySelector('.tick');
if(b){b.classList.toggle('done');b.closest('.task').classList.toggle('is-done');toast(b.classList.contains('done')?'Afgevinkt (demo: niet opgeslagen)':'Heropend (demo)');}
else{toast('Demo: in de echte versie wordt dit opgeslagen.');}});
document.addEventListener('change',function(ev){if(ev.target.name==='p'){if(ev.target.value){location.href='project-'+ev.target.value+'.html';}return;}
if(ev.target.matches('select[data-auto]')){
var card=ev.target.closest('.card');if(card){card.className=card.className.replace(/status-\\w+/,'status-'+ev.target.value);}
toast('Demo: status wordt "'+ev.target.selectedOptions[0].text+'" (niet opgeslagen)');}});
"""
DEMO_CSS = """
.demo-banner{background:#2a2110;border-bottom:1px solid #5c4614;color:#fbbf24;font-size:13px;padding:8px 16px;text-align:center}
#toast{position:fixed;left:50%;bottom:calc(84px + env(safe-area-inset-bottom));transform:translateX(-50%) translateY(20px);
opacity:0;background:#22d3ee;color:#04252c;font-weight:700;padding:10px 16px;border-radius:99px;transition:.2s;z-index:50;
pointer-events:none;font-size:14px;max-width:90vw;text-align:center}
#toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
@media (min-width:760px){#toast{bottom:24px}}
"""


def file_for(path: str) -> str | None:
    path = path.split("#")[0]
    base, _, query = path.partition("?")
    base = base.rstrip("/") or "/"
    if base == "/":
        return "index.html"
    if base in ("/projecten", "/sollicitaties", "/overzicht", "/inbox"):
        return base[1:] + ".html"
    if base == "/week":
        m = re.search(r"w=(-?\d+)", query)
        w = int(m[1]) if m else 0
        return "week.html" if w == 0 else (f"week-{-w}.html" if -2 <= w < 0 else None)
    if base in ("/zoek", "/snel"):
        return base[1:] + ".html"
    if base == "/taken":
        m = re.search(r"eigenaar=(Pascal|Claude)", query)
        return f"taken-{m[1].lower()}.html" if m else "taken.html"
    m = re.fullmatch(r"/(project|taak|sollicitatie)/([\w-]+)", base)
    if m:
        return f"{m[1]}-{m[2]}.html"
    if base in ("/style.css", "/icon.svg"):
        return base[1:]
    if base == "/app.js":
        return "demo.js"
    return None


def build_db(path: Path, today: dt.date) -> None:
    conn = db.connect(path)
    db.init(conn)
    seed.seed_projects(conn)
    pid = {r["slug"]: r["id"] for r in conn.execute("SELECT id, slug FROM projects")}
    for proj, blok, titel, days, status, owner in DEMO_TASKS:
        deadline = (today + dt.timedelta(days=days)).isoformat() if days is not None else None
        conn.execute("INSERT INTO tasks (project_id, titel, blok, deadline, status, eigenaar, bron) "
                     "VALUES (?,?,?,?,?,?, 'demo')", (pid[proj], titel, blok, deadline, status, owner))
    for proj, blok, titel, days in DEMO_DONE:
        when = (today + dt.timedelta(days=days)).isoformat() + " 12:00:00"
        conn.execute("INSERT INTO tasks (project_id, titel, blok, status, afgerond, bron) "
                     "VALUES (?,?,?,'klaar',?, 'demo')", (pid[proj], titel, blok, when))
    for i in range(3):
        conn.execute("INSERT INTO tasks (project_id, titel, status, bron, aangemaakt) VALUES (?,?,?,?,?)",
                     (pid["ownstack"], f"Nieuwe taak {i + 1}", "geschrapt", "dashboard",
                      today.isoformat() + " 09:00:00"))
    plan = importer.Plan()
    importer.plan_applications(importer.Config(vault=Path("."), database=path, output=path.parent), today, plan)
    importer.apply(conn, plan)
    for a in DEMO_APPS:
        a = dict(a, bron="demo", notities="Fictief voorbeeld voor de demo.")
        cur = conn.execute(f"INSERT INTO applications ({', '.join(a)}) VALUES ({', '.join('?' * len(a))})",
                           tuple(a.values()))
        if a["fase"] == "gesprek":
            conn.execute("INSERT INTO events(soort, object_id, details, tijd) VALUES "
                         "('application_phase', ?, '{\"naar\": \"gesprek\"}', ?)",
                         (cur.lastrowid, today.isoformat() + " 10:00:00"))
    conn.execute("UPDATE applications SET sluitingsdatum=? WHERE werkgever='Bencom Group'",
                 ((today + dt.timedelta(days=6)).isoformat(),))
    # new features: top 3, pinned next step, snooze, follow-ups, project activity
    iso = lambda days: (today + dt.timedelta(days=days)).isoformat()  # noqa: E731
    tid = {r["titel"]: r["id"] for r in conn.execute("SELECT id, titel FROM tasks")}
    for titel in ("Kiezen: Payhip of WooCommerce + Mollie", "Privacy- en cookieverklaring nalopen"):
        conn.execute("UPDATE tasks SET top_datum=? WHERE id=?", (iso(0), tid[titel]))
    conn.execute("UPDATE tasks SET top_datum=? WHERE id=?", (iso(-1), tid["Itch.io-pagina en screenshots klaarzetten"]))
    conn.execute("UPDATE projects SET volgende_taak=? WHERE slug='edel-dsign'", (tid["Domein en hosting regelen"],))
    conn.execute("UPDATE tasks SET wacht_tot=? WHERE id=?", (iso(5), tid["Bluesky: wekelijks één homelab-tip posten"]))
    conn.execute("UPDATE tasks SET wacht_tot=?, beschrijving=? WHERE id=?",
                 (iso(4), "Eerst Search Console koppelen.", tid["Search Console koppelen"]))
    for werkgever, sent, follow in (("Voorbeeld Installatietechniek", -8, -1), ("Voorbeeld Webshop", -15, None),
                                    ("Voorbeeld Media BV", -21, None), ("Voorbeeld Logistiek", -30, None)):
        conn.execute("UPDATE applications SET verstuurd_op=?, opvolgen_op=? WHERE werkgever=?",
                     (iso(sent), iso(follow) if follow is not None else None, werkgever))
    for slug, days in (("sollicitaties", -1), ("ownstack", 0), ("klaarkit", -2), ("edel-dsign", -4),
                       ("talecartridge", -1), ("boreas-lumen", -6), ("youtube", -3), ("hp-lore-animaties", -9),
                       ("idle-slots", -12), ("hiddenknowledge", -5), ("kanaallab", -24)):
        conn.execute("UPDATE projects SET laatste_activiteit=? WHERE slug=?", (iso(days), slug))
    # history for the month chart: tasks done / created in earlier months
    for months_back, done_n, new_n in ((5, 2, 4), (4, 5, 6), (3, 3, 8), (2, 9, 5), (1, 12, 7)):
        day = (today.replace(day=1) - dt.timedelta(days=30 * months_back - 14)).isoformat() + " 12:00:00"
        for i in range(done_n):
            conn.execute("INSERT INTO tasks (project_id, titel, status, afgerond, aangemaakt, bron) "
                         "VALUES (?,?,'klaar',?,?,'demo')", (pid["ownstack"], f"Eerdere taak {i + 1}", day, day))
        for i in range(new_n):
            conn.execute("INSERT INTO tasks (project_id, titel, status, aangemaakt, bron) "
                         "VALUES (?,?,'geschrapt',?,'dashboard')", (pid["klaarkit"], f"Eerdere nieuwe taak {i + 1}", day))
    # activity log for the project pages
    for tid, van, naar, days in ((1, "open", "bezig", -3), (16, "open", "bezig", -1), (23, "open", "klaar", -6)):
        conn.execute("INSERT INTO events(soort, object_id, details, tijd) VALUES ('task_status', ?, ?, ?)",
                     (tid, f'{{"van": "{van}", "naar": "{naar}"}}',
                      (today + dt.timedelta(days=days)).isoformat() + " 15:00:00"))
    # example metrics (made up) so the project page shows numbers with a trend
    for d in range(0, 15):
        day = (today - dt.timedelta(days=d)).isoformat()
        for slug, bron, key, base, step in (("ownstack", "search_console", "kliks", 61, 2.2),
                                            ("ownstack", "search_console", "vertoningen", 3900, 70),
                                            ("ownstack", "wordpress", "posts gepubliceerd", 48, 0.3),
                                            ("talecartridge", "itch.io", "downloads", 140, 6)):
            conn.execute("INSERT INTO metrics VALUES (?,?,?,?,?,?)",
                         (day, slug, bron, key, round(base - step * d), day + "T06:00:00"))
    # inbox proposals as Claude in the chat would write them
    service.receive(conn, ["klaar #2", "wacht #20 " + iso(10), "nieuw klaarkit: FAQ-pagina schrijven | deadline 22 dec | eigenaar Claude | blok Site",
                           "sollicitatie Garage TDI: verstuurd", "project kanaallab gepauzeerd",
                           "Let op: Mirewick-trailer is nog niet geëxporteerd"], "vault", today)
    conn.commit()
    conn.close()


def render(app: App, path: str) -> str:
    out = {}

    def start_response(status, headers):
        out["status"] = status

    path_info, _, query = path.partition("?")
    environ = {"REQUEST_METHOD": "GET", "PATH_INFO": path_info, "QUERY_STRING": query,
               "wsgi.input": io.BytesIO(), "wsgi.url_scheme": "http", "HTTP_COOKIE": ""}
    body = b"".join(app(environ, start_response)).decode("utf-8")
    if not out["status"].startswith("200"):
        raise RuntimeError(f"{path}: {out['status']}")
    return body


def build(out_dir: Path, today: dt.date | None = None) -> list[Path]:
    today = today or dt.date.today()
    tmp = Path(tempfile.mkdtemp())
    build_db(tmp / "demo.db", today)
    app = App(tmp / "demo.db", require_login=False, today=today)
    conn = app.conn()
    history = {f"/taak/{r[0]}" for r in conn.execute("SELECT id FROM tasks WHERE titel LIKE 'Eerdere%'")}
    conn.close()

    def target(link: str) -> str | None:
        return None if link.split("?")[0] in history else file_for(link)

    out_dir.mkdir(parents=True, exist_ok=True)

    pending, done = ["/"], set()
    banner = ("<div class='demo-banner'>Demo met voorbeelddata · niets wordt opgeslagen</div>")
    while pending:
        path = pending.pop()
        name = file_for(path)
        if not name or name in done or not name.endswith(".html"):
            continue
        done.add(name)
        html = render(app, path)
        for attr, _, link in PAGE_RE.findall(html):
            if attr == "href" and target(link) and target(link) not in done:
                pending.append(link)

        def repl(m):
            dest = target(m[3])
            if m[1] == "action":
                return f"{m[1]}={m[2]}#{m[2]}"
            if dest:
                return f"{m[1]}={m[2]}{dest}{m[2]}"
            return f"{m[1]}={m[2]}#{m[2]}" if m[3].startswith("/") and not m[3].startswith("//") else m[0]
        html = PAGE_RE.sub(repl, html)
        html = html.replace("<link rel='manifest' href='/manifest.webmanifest'>", "")
        html = html.replace("<header class='top'>", banner + "<header class='top'>", 1)
        html = re.sub(r"(</title>)", r"\1" + SEARCH_META, html, count=1)
        (out_dir / name).write_text(html, encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8") + DEMO_CSS
    (out_dir / "style.css").write_text(css, encoding="utf-8")
    (out_dir / "demo.js").write_text(DEMO_JS, encoding="utf-8")
    shutil.copy(STATIC / "icon.svg", out_dir / "icon.svg")
    shutil.rmtree(tmp, ignore_errors=True)
    return sorted(out_dir.iterdir())
