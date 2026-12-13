"""Shared logic for sync, inbox proposals and the vault export.

Used by the web app (API + inbox screen) and by the laptop command when it runs
against a local database.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3

from . import db, importer
from . import markdown as md

TASK_STATUS = ["open", "bezig", "wacht", "klaar", "geschrapt"]
PROJECT_STATUS = ["focus", "actief", "gepauzeerd", "idee", "archief"]
PHASES = ["te_doen", "verstuurd", "reactie", "gesprek", "aanbod", "afgewezen", "vervallen"]
PHASE_LABEL = {"te_doen": "te doen", "verstuurd": "verstuurd", "reactie": "reactie", "gesprek": "gesprek",
               "aanbod": "aanbod", "afgewezen": "afgewezen", "vervallen": "vervallen"}

INBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox (
    id         INTEGER PRIMARY KEY,
    tekst      TEXT NOT NULL,          -- the line as written
    soort      TEXT NOT NULL,          -- parsed command
    data       TEXT,                   -- JSON
    status     TEXT NOT NULL DEFAULT 'open'
               CHECK (status IN ('open','doorgevoerd','afgewezen','mislukt')),
    resultaat  TEXT,
    bron       TEXT,                   -- 'vault' or 'dashboard'
    aangemaakt TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    verwerkt   TEXT
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(INBOX_SCHEMA)


def log(conn, soort, object_id, details) -> None:
    conn.execute("INSERT INTO events(soort, object_id, details) VALUES (?,?,?)",
                 (soort, object_id, json.dumps(details, ensure_ascii=False)))


# ------------------------------------------------------------------ inbox parsing

def _phase(word: str) -> str | None:
    w = word.strip().lower().replace(" ", "_")
    if w in PHASES:
        return w
    for p in PHASES:
        if p.startswith(w) or PHASE_LABEL[p].startswith(word.strip().lower()):
            return p
    return None


def _opts(parts: list[str], today: dt.date) -> dict:
    out = {}
    for part in parts:
        k, _, v = part.strip().partition(" ")
        k, v = k.lower().rstrip(":"), v.strip()
        if k == "deadline":
            d = md.find_date(v, today)
            out["deadline"] = d.isoformat() if d else None
        elif k == "eigenaar" and v.capitalize() in ("Pascal", "Claude"):
            out["eigenaar"] = v.capitalize()
        elif k == "blok" and v:
            out["blok"] = v
        elif k in ("prioriteit", "prio") and v in ("1", "2", "3", "hoog", "normaal", "laag"):
            out["prioriteit"] = {"hoog": 1, "normaal": 2, "laag": 3}.get(v, int(v) if v.isdigit() else 2)
        elif k in ("beschrijving", "notitie") and v:
            out["beschrijving"] = v
    return out


def parse_command(line: str, today: dt.date) -> tuple[str, dict]:
    """One inbox line -> (soort, data). Unknown lines become 'notitie'."""
    s = re.sub(r"^\s*(?:[-*+]\s+)?(?:\[.\]\s+)?", "", line).strip()
    low = s.lower()
    m = re.match(r"(klaar|afgerond|gedaan)\s+#(\d+)\s*$", low)
    if m:
        return "taak_status", {"id": int(m[2]), "status": "klaar"}
    m = re.match(r"(geschrapt|schrappen|schrap)\s+#(\d+)\s*$", low)
    if m:
        return "taak_status", {"id": int(m[2]), "status": "geschrapt"}
    m = re.match(r"status\s+#(\d+)\s+(\w+)\s*$", low)
    if m and m[2] in TASK_STATUS:
        return "taak_status", {"id": int(m[1]), "status": m[2]}
    m = re.match(r"deadline\s+#(\d+)\s+(.+)$", s, re.I)
    if m:
        d = md.find_date(m[2], today)
        if d or m[2].strip().lower() in ("geen", "-"):
            return "taak_wijzig", {"id": int(m[1]), "velden": {"deadline": d.isoformat() if d else None}}
    m = re.match(r"wacht\s+#(\d+)\s+(.+)$", s, re.I)
    if m:
        d = md.find_date(m[2], today)
        if d:
            return "taak_wacht", {"id": int(m[1]), "tot": d.isoformat()}
    m = re.match(r"eigenaar\s+#(\d+)\s+(pascal|claude)\s*$", low)
    if m:
        return "taak_wijzig", {"id": int(m[1]), "velden": {"eigenaar": m[2].capitalize()}}
    m = re.match(r"wijzig\s+#(\d+)\s*\|(.+)$", s, re.I)
    if m:
        parts = m[2].split("|")
        velden = _opts(parts, today)
        for part in parts:
            k, _, v = part.strip().partition(" ")
            if k.lower() == "titel" and v.strip():
                velden["titel"] = v.strip()
        if velden:
            return "taak_wijzig", {"id": int(m[1]), "velden": velden}
    m = re.match(r"(?:nieuw|nieuwe taak|taak)\s+([^:|]+?)\s*:\s*(.+)$", s, re.I)
    if m and not m[1].lower().startswith("sollicitatie"):
        parts = m[2].split("|")
        data = {"project": m[1].strip(), "titel": parts[0].strip()}
        data.update(_opts(parts[1:], today))
        if "deadline" not in data:
            d = md.find_date(data["titel"], today)
            if d:
                data["deadline"] = d.isoformat()
        return "taak_nieuw", data
    m = re.match(r"project\s+(.+?)\s+(focus|actief|gepauzeerd|idee|archief)\s*$", s, re.I)
    if m:
        return "project_status", {"project": m[1].strip(), "status": m[2].lower()}
    m = re.match(r"mijlpaal\s+([^:]+?)\s*:\s*(.+)$", s, re.I)
    if m:
        d = md.find_date(m[2], today)
        return "project_mijlpaal", {"project": m[1].strip(), "mijlpaal": m[2].strip(),
                                    "datum": d.isoformat() if d else None}
    m = re.match(r"opvolgen\s+(.+?)\s*:\s*(.+)$", s, re.I)
    if m and md.find_date(m[2], today):
        return "sollicitatie_opvolgen", {"werkgever": m[1].strip(), "op": md.find_date(m[2], today).isoformat()}
    m = re.match(r"sollicitatie\s+nieuw\s*:\s*(.+)$", s, re.I)
    if m:
        p = [x.strip() for x in m[1].split("|")]
        return "sollicitatie_nieuw", {"werkgever": p[0], "functie": p[1] if len(p) > 1 else None,
                                      "plaats": p[2] if len(p) > 2 else None}
    m = re.match(r"sollicitatie\s+(.+?)\s*:\s*(.+)$", s, re.I)
    if m:
        fase = _phase(m[2])
        if fase:
            return "sollicitatie_fase", {"werkgever": m[1].strip(), "fase": fase}
        return "sollicitatie_actie", {"werkgever": m[1].strip(), "volgende_actie": m[2].strip()}
    return "notitie", {"tekst": s}


def is_safe(soort: str, data: dict) -> bool:
    """Commands that only add or tick off work, never remove or reprioritise projects."""
    if soort == "taak_status":
        return data.get("status") in ("klaar", "bezig", "open")
    return soort in ("taak_nieuw", "taak_wacht", "sollicitatie_actie", "sollicitatie_opvolgen")


def receive(conn: sqlite3.Connection, lines: list[str], bron: str, today: dt.date) -> int:
    ensure(conn)
    auto = bron == "vault" and db.setting(conn, "inbox_auto_veilig", "0") == "1"
    n = 0
    for line in lines:
        if not line.strip():
            continue
        soort, data = parse_command(line, today)
        cur = conn.execute("INSERT INTO inbox (tekst, soort, data, bron) VALUES (?,?,?,?)",
                           (line.strip()[:1000], soort, json.dumps(data, ensure_ascii=False), bron))
        n += 1
        if auto and is_safe(soort, data):
            process(conn, cur.lastrowid, True, auto=True)
    conn.commit()
    return n


# ------------------------------------------------------------------ describe / apply

def find_project(conn, name: str):
    n = name.strip().lower()
    rows = conn.execute("SELECT * FROM projects").fetchall()
    for r in rows:
        if n in (r["slug"], r["naam"].lower()):
            return r
    hits = [r for r in rows if r["slug"].startswith(n) or r["naam"].lower().startswith(n)]
    return hits[0] if len(hits) == 1 else None


def find_application(conn, name: str):
    n = name.strip().lower()
    rows = conn.execute("SELECT * FROM applications WHERE lower(werkgever)=?", (n,)).fetchall()
    if len(rows) == 1:
        return rows[0]
    rows = conn.execute("SELECT * FROM applications WHERE lower(werkgever) LIKE ?", (f"%{n}%",)).fetchall()
    return rows[0] if len(rows) == 1 else None


def describe(conn, item) -> str:
    d = json.loads(item["data"] or "{}")
    s = item["soort"]
    if s in ("taak_status", "taak_wijzig"):
        t = conn.execute("SELECT titel FROM tasks WHERE id=?", (d["id"],)).fetchone()
        name = f"#{d['id']} {t['titel']}" if t else f"#{d['id']} (bestaat niet)"
        if s == "taak_status":
            return f"Taak {name} → {d['status']}"
        return f"Taak {name}: " + ", ".join(f"{k} = {v or '—'}" for k, v in d["velden"].items())
    if s == "taak_wacht":
        t = conn.execute("SELECT titel FROM tasks WHERE id=?", (d["id"],)).fetchone()
        return f"Taak #{d['id']} {t['titel'] if t else '(bestaat niet)'}: wacht tot {d['tot']}"
    if s == "sollicitatie_opvolgen":
        return f"Sollicitatie {d['werkgever']}: opvolgen op {d['op']}"
    if s == "taak_nieuw":
        p = find_project(conn, d["project"])
        extra = ", ".join(f"{k} {v}" for k, v in d.items() if k not in ("project", "titel") and v)
        return (f"Nieuwe taak voor {p['naam'] if p else d['project'] + ' (onbekend project)'}: "
                f"{d['titel']}" + (f" ({extra})" if extra else ""))
    if s == "project_status":
        p = find_project(conn, d["project"])
        return f"Project {p['naam'] if p else d['project'] + ' (onbekend)'} → {d['status']}"
    if s == "project_mijlpaal":
        p = find_project(conn, d["project"])
        return f"Mijlpaal {p['naam'] if p else d['project'] + ' (onbekend)'}: {d['mijlpaal']}"
    if s == "sollicitatie_fase":
        return f"Sollicitatie {d['werkgever']} → {PHASE_LABEL[d['fase']]}"
    if s == "sollicitatie_actie":
        return f"Sollicitatie {d['werkgever']}: volgende actie '{d['volgende_actie']}'"
    if s == "sollicitatie_nieuw":
        return "Nieuwe sollicitatie: " + " · ".join(x for x in (d["werkgever"], d.get("functie"), d.get("plaats")) if x)
    return f"Notitie: {d.get('tekst', item['tekst'])}"


def set_task_status(conn, tid: int, status: str) -> bool:
    old = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
    if not old or status not in TASK_STATUS:
        return False
    if old["status"] != status:
        conn.execute("UPDATE tasks SET status=?, afgerond=CASE WHEN ?='klaar' THEN datetime('now','localtime') "
                     "ELSE NULL END, bijgewerkt=datetime('now','localtime') WHERE id=?", (status, status, tid))
        log(conn, "task_status", tid, {"van": old["status"], "naar": status})
    return True


def set_phase(conn, aid: int, fase: str) -> bool:
    old = conn.execute("SELECT fase FROM applications WHERE id=?", (aid,)).fetchone()
    if not old or fase not in PHASES:
        return False
    if old["fase"] != fase:
        conn.execute("UPDATE applications SET fase=?, te_bevestigen=0, bijgewerkt=datetime('now','localtime') "
                     "WHERE id=?", (fase, aid))
        log(conn, "application_phase", aid, {"van": old["fase"], "naar": fase})
        today = dt.date.today()
        if fase == "verstuurd":
            days = int(db.setting(conn, "opvolg_dagen", "7"))
            conn.execute("UPDATE applications SET verstuurd_op=COALESCE(verstuurd_op, ?), opvolgen_op=? WHERE id=?",
                         (today.isoformat(), (today + dt.timedelta(days=days)).isoformat(), aid))
        elif fase in ("aanbod", "afgewezen", "vervallen", "te_doen"):
            conn.execute("UPDATE applications SET opvolgen_op=NULL WHERE id=?", (aid,))
        elif fase in ("reactie", "gesprek"):
            # keep a follow-up only if one was set by hand for later
            conn.execute("UPDATE applications SET opvolgen_op=NULL WHERE id=? AND opvolgen_op<=?",
                         (aid, today.isoformat()))
    return True


def apply_item(conn, item) -> tuple[str, str]:
    """Carry out one proposal. Returns (status, resultaat)."""
    d = json.loads(item["data"] or "{}")
    s = item["soort"]
    if s == "taak_status":
        return ("doorgevoerd", "") if set_task_status(conn, d["id"], d["status"]) else ("mislukt", "Taak niet gevonden")
    if s == "taak_wijzig":
        if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (d["id"],)).fetchone():
            return "mislukt", "Taak niet gevonden"
        allowed = {k: v for k, v in d["velden"].items()
                   if k in ("titel", "deadline", "eigenaar", "blok", "prioriteit", "beschrijving")}
        if allowed:
            conn.execute(f"UPDATE tasks SET {', '.join(f'{k}=?' for k in allowed)}, "
                         "bijgewerkt=datetime('now','localtime') WHERE id=?", (*allowed.values(), d["id"]))
        return "doorgevoerd", ""
    if s == "taak_wacht":
        if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (d["id"],)).fetchone():
            return "mislukt", "Taak niet gevonden"
        conn.execute("UPDATE tasks SET wacht_tot=?, bijgewerkt=datetime('now','localtime') WHERE id=?",
                     (d["tot"], d["id"]))
        return "doorgevoerd", ""
    if s == "sollicitatie_opvolgen":
        a = find_application(conn, d["werkgever"])
        if not a:
            return "mislukt", f"Sollicitatie '{d['werkgever']}' niet (eenduidig) gevonden"
        conn.execute("UPDATE applications SET opvolgen_op=? WHERE id=?", (d["op"], a["id"]))
        return "doorgevoerd", ""
    if s == "taak_nieuw":
        p = find_project(conn, d["project"])
        if not p:
            return "mislukt", f"Project '{d['project']}' niet gevonden"
        cur = conn.execute(
            "INSERT INTO tasks (project_id, titel, blok, deadline, eigenaar, prioriteit, beschrijving, bron) "
            "VALUES (?,?,?,?,?,?,?,'inbox')",
            (p["id"], d["titel"][:300], d.get("blok"), d.get("deadline"), d.get("eigenaar", "Pascal"),
             d.get("prioriteit"), d.get("beschrijving")))
        log(conn, "task_created", cur.lastrowid, {"bron": "inbox"})
        return "doorgevoerd", f"Taak #{cur.lastrowid}"
    if s == "project_status":
        p = find_project(conn, d["project"])
        if not p:
            return "mislukt", f"Project '{d['project']}' niet gevonden"
        conn.execute("UPDATE projects SET status=?, bijgewerkt=datetime('now','localtime') WHERE id=?",
                     (d["status"], p["id"]))
        log(conn, "project_status", None, {"project": p["slug"], "naar": d["status"]})
        return "doorgevoerd", ""
    if s == "project_mijlpaal":
        p = find_project(conn, d["project"])
        if not p:
            return "mislukt", f"Project '{d['project']}' niet gevonden"
        conn.execute("UPDATE projects SET mijlpaal=?, mijlpaal_datum=COALESCE(?, mijlpaal_datum), "
                     "bijgewerkt=datetime('now','localtime') WHERE id=?", (d["mijlpaal"], d["datum"], p["id"]))
        return "doorgevoerd", ""
    if s in ("sollicitatie_fase", "sollicitatie_actie"):
        a = find_application(conn, d["werkgever"])
        if not a:
            return "mislukt", f"Sollicitatie '{d['werkgever']}' niet (eenduidig) gevonden"
        if s == "sollicitatie_fase":
            set_phase(conn, a["id"], d["fase"])
        else:
            conn.execute("UPDATE applications SET volgende_actie=?, bijgewerkt=datetime('now','localtime') "
                         "WHERE id=?", (d["volgende_actie"], a["id"]))
        return "doorgevoerd", ""
    if s == "sollicitatie_nieuw":
        if find_application(conn, d["werkgever"]):
            return "mislukt", "Bestaat al"
        conn.execute("INSERT INTO applications (werkgever, functie, plaats, spoor, bron) VALUES (?,?,?,?,'inbox')",
                     (d["werkgever"], d.get("functie"), d.get("plaats"),
                      importer.guess_track(f"{d.get('functie') or ''} {d['werkgever']}")))
        return "doorgevoerd", ""
    return "doorgevoerd", "Notitie gelezen"


def process(conn, item_id: int, accept: bool, auto: bool = False) -> None:
    ensure(conn)
    item = conn.execute("SELECT * FROM inbox WHERE id=? AND status='open'", (item_id,)).fetchone()
    if not item:
        return
    status, result = apply_item(conn, item) if accept else ("afgewezen", "")
    if auto and status == "doorgevoerd":
        result = ("automatisch" + (f" · {result}" if result else ""))
    conn.execute("UPDATE inbox SET status=?, resultaat=?, verwerkt=datetime('now','localtime') WHERE id=?",
                 (status, result or None, item_id))
    conn.commit()


# ------------------------------------------------------------------ focus helpers

def next_step(conn, project, today: dt.date | None = None):
    """The pinned next step, or the most obvious open task: bezig, then deadline, priority, age.
    Tasks snoozed until a later date ("wacht tot") are skipped unless pinned."""
    today = (today or dt.date.today()).isoformat()
    if project["volgende_taak"]:
        t = conn.execute("SELECT * FROM tasks WHERE id=? AND status IN ('open','bezig','wacht')",
                         (project["volgende_taak"],)).fetchone()
        if t:
            return t, True
    t = conn.execute(
        "SELECT * FROM tasks WHERE project_id=? AND status IN ('open','bezig') "
        "AND (wacht_tot IS NULL OR wacht_tot <= ?) ORDER BY status='bezig' DESC, deadline IS NULL, deadline, COALESCE(prioriteit,2), id LIMIT 1",
        (project["id"], today)).fetchone()
    return t, False


def project_activity(conn) -> dict:
    """Last real activity per project slug (ISO date): vault edits, task changes, tasks added by hand."""
    out = {}
    for r in conn.execute(
            "SELECT p.slug, MAX(x) FROM projects p LEFT JOIN ("
            " SELECT project_id pid, substr(ev.tijd,1,10) x FROM events ev JOIN tasks t ON t.id=ev.object_id "
            "  WHERE ev.soort='task_status'"
            " UNION ALL SELECT project_id, substr(aangemaakt,1,10) FROM tasks WHERE bron IN ('dashboard','inbox')"
            ") a ON a.pid=p.id GROUP BY p.id"):
        out[r[0]] = r[1]
    for r in conn.execute("SELECT slug, laatste_activiteit FROM projects WHERE laatste_activiteit IS NOT NULL"):
        if not out.get(r[0]) or r[1] > out[r[0]]:
            out[r[0]] = r[1]
    return out


def focus_signals(conn, today: dt.date) -> dict:
    """Too many focus projects, and focus/actief projects that have been quiet for a while."""
    max_focus = int(db.setting(conn, "max_focus", "3"))
    quiet_days = int(db.setting(conn, "stil_na_dagen", "14"))
    projects = conn.execute("SELECT * FROM projects WHERE status IN ('focus','actief') AND ouder_slug IS NULL "
                            "ORDER BY volgorde").fetchall()
    focus = [p for p in projects if p["status"] == "focus"]
    act = project_activity(conn)
    quiet = []
    for p in projects:
        snooze = db.setting(conn, f"stil_negeren:{p['slug']}")
        if snooze and snooze >= today.isoformat():
            continue
        last = act.get(p["slug"])
        days = (today - dt.date.fromisoformat(last)).days if last else None
        if days is None or days >= quiet_days:
            quiet.append({"slug": p["slug"], "naam": p["naam"], "status": p["status"], "dagen": days})
    return {"max_focus": max_focus, "focus": [p["naam"] for p in focus], "te_veel": len(focus) > max_focus,
            "stil": quiet, "stil_na": quiet_days}


STAGES = ["verstuurd", "reactie", "gesprek", "aanbod"]


def funnel(conn) -> list[dict]:
    """Per track: how many applications ever reached each stage (from current phase + phase history)."""
    reached: dict[int, set] = {}
    for r in conn.execute("SELECT object_id, json_extract(details,'$.naar') FROM events "
                          "WHERE soort='application_phase'"):
        reached.setdefault(r[0], set()).add(r[1])
    rows = []
    for spoor in ("marketing/SEA", "techniek/handwerk", "overig"):
        apps = conn.execute("SELECT id, fase, verstuurd_op FROM applications WHERE spoor=?", (spoor,)).fetchall()
        counts = dict.fromkeys(STAGES, 0)
        for a in apps:
            seen = set(reached.get(a["id"], set())) | {a["fase"]}
            if a["verstuurd_op"]:
                seen.add("verstuurd")
            top = max((STAGES.index(s) for s in seen if s in STAGES), default=-1)
            if seen & {"afgewezen", "vervallen"} and top < 0 and a["fase"] != "te_doen":
                top = 0  # rejected after sending
            for i in range(top + 1):
                counts[STAGES[i]] += 1
        rows.append({"spoor": spoor, "totaal": len(apps), **counts})
    return rows


def parse_quick(text: str, today: dt.date, conn, default_project: str | None = None) -> dict | None:
    """'klaarkit: FAQ schrijven 20 dec @claude !' -> task fields. None if no project could be found."""
    t = text.strip()
    project = None
    m = re.match(r"([^:]{1,40}):\s*(.+)$", t)
    if m:
        project = find_project(conn, m[1])
        if project:
            t = m[2].strip()
    if not project and default_project:
        project = find_project(conn, default_project)
    if not project or not t:
        return None
    owner = "Claude" if re.search(r"(^|\s)@claude\b", t, re.I) else "Pascal"
    t = re.sub(r"(^|\s)@(claude|pascal)\b", " ", t, flags=re.I)
    prio = 1 if re.search(r"(^|\s)!(\s|$)", t) else None
    t = re.sub(r"(^|\s)!(?=\s|$)", " ", t)
    deadline = md.find_date(t, today)
    return {"project_id": project["id"], "project": project["slug"], "titel": re.sub(r"\s+", " ", t).strip(),
            "deadline": deadline.isoformat() if deadline else None, "eigenaar": owner, "prioriteit": prio}


def week_bounds(day: dt.date) -> tuple[dt.date, dt.date]:
    start = day - dt.timedelta(days=day.weekday())
    return start, start + dt.timedelta(days=7)


def week_data(conn, day: dt.date) -> dict:
    start, end = week_bounds(day)
    s, e_ = start.isoformat(), end.isoformat()
    done = [dict(r) for r in conn.execute(
        "SELECT t.id, t.titel, p.naam project, p.slug, t.eigenaar, t.afgerond FROM tasks t "
        "JOIN projects p ON p.id=t.project_id WHERE t.status='klaar' AND t.afgerond>=? AND t.afgerond<? "
        "ORDER BY p.volgorde, t.afgerond", (s, e_))]
    new = conn.execute("SELECT COUNT(*) FROM tasks WHERE bron IN ('dashboard','inbox') AND aangemaakt>=? "
                       "AND aangemaakt<?", (s, e_)).fetchone()[0]
    late = [dict(r) for r in conn.execute(
        "SELECT t.id, t.titel, p.naam project, t.deadline FROM tasks t JOIN projects p ON p.id=t.project_id "
        "WHERE t.status IN ('open','bezig','wacht') AND t.deadline<? ORDER BY t.deadline",
        (min(e_, (dt.date.today() + dt.timedelta(days=1)).isoformat()),))]
    phases = [dict(r) for r in conn.execute(
        "SELECT a.werkgever, json_extract(ev.details,'$.naar') naar, ev.tijd FROM events ev "
        "JOIN applications a ON a.id=ev.object_id WHERE ev.soort='application_phase' AND ev.tijd>=? AND ev.tijd<? "
        "ORDER BY ev.tijd", (s, e_))]
    act = project_activity(conn)
    touched = [r["naam"] for r in conn.execute("SELECT slug, naam FROM projects WHERE status IN ('focus','actief') "
                                               "ORDER BY volgorde") if (act.get(r["slug"]) or "") >= s]
    still = [r["naam"] for r in conn.execute("SELECT slug, naam FROM projects WHERE status IN ('focus','actief') "
                                             "ORDER BY volgorde") if (act.get(r["slug"]) or "") < s]
    iso = start.isocalendar()
    return {"start": s, "eind": (end - dt.timedelta(days=1)).isoformat(), "week": iso[1], "jaar": iso[0],
            "afgerond": done, "nieuw": new, "te_laat": late, "sollicitaties": phases,
            "actief": touched, "stil": still}


def render_week(w: dict) -> str:
    out = [f"# Dashboard — Week {w['week']:02d} ({w['jaar']})", "",
           f"Weekoverzicht van {w['start']} t/m {w['eind']}, automatisch gemaakt door het dashboard.", "",
           "## In het kort", "",
           f"- Afgerond: {len(w['afgerond'])} taken (nieuw erbij: {w['nieuw']})",
           f"- Te laat: {len(w['te_laat'])} taken",
           f"- Sollicitaties: {len(w['sollicitaties'])} statuswijzigingen",
           f"- Projecten met activiteit: {', '.join(w['actief']) or 'geen'}",
           f"- Stil deze week: {', '.join(w['stil']) or 'geen'}", "", "## Afgerond", ""]
    cur = None
    for t in w["afgerond"]:
        if t["project"] != cur:
            cur = t["project"]
            out += ([""] if out[-1] else []) + [f"### {cur}", ""]
        out.append(f"- #{t['id']} {t['titel']}" + (" (Claude)" if t["eigenaar"] == "Claude" else ""))
    if not w["afgerond"]:
        out.append("- Niets afgerond.")
    out += ["", "## Te laat", ""]
    out += [f"- #{t['id']} {t['deadline']} · {t['project']} · {t['titel']}" for t in w["te_laat"]] or ["- Niets."]
    out += ["", "## Sollicitaties", ""]
    out += [f"- {a['tijd'][:10]} {a['werkgever']} → {PHASE_LABEL.get(a['naar'], a['naar'])}"
            for a in w["sollicitaties"]] or ["- Geen wijzigingen."]
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ sync + export

def month_bounds(day: dt.date) -> tuple[str, str]:
    start = day.replace(day=1)
    end = (start + dt.timedelta(days=32)).replace(day=1)
    return start.isoformat(), end.isoformat()


def sync(conn, payload: dict, today: dt.date) -> dict:
    """Apply a laptop sync: vault import, project activity and inbox lines. Returns the export."""
    ensure(conn)
    known = {r[0] for r in conn.execute("SELECT slug FROM projects")}
    plan = importer.Plan(tasks=[t for t in payload.get("tasks", []) if t.get("project") in known],
                         applications=payload.get("applications", []))
    result = importer.apply(conn, plan)
    for slug, day in (payload.get("activiteit") or {}).items():
        conn.execute("UPDATE projects SET laatste_activiteit=? WHERE slug=? AND "
                     "(laatste_activiteit IS NULL OR laatste_activiteit<?)", (day, slug, day))
    conn.commit()
    result["inbox_ontvangen"] = receive(conn, payload.get("inbox") or [], "vault", today)
    result["export"] = export(conn, today)
    return result


def export(conn, today: dt.date) -> dict:
    """Data for the vault: tasks.json content and the body of the status note."""
    ensure(conn)
    projects = [dict(r) for r in conn.execute(
        "SELECT p.slug, p.naam, p.status, p.mijlpaal, p.mijlpaal_datum, p.laatste_activiteit, "
        "COALESCE(SUM(t.status IN ('open','bezig','wacht')),0) open, COALESCE(SUM(t.status='klaar'),0) klaar "
        "FROM projects p LEFT JOIN tasks t ON t.project_id=p.id GROUP BY p.id ORDER BY p.volgorde")]
    recent = (today - dt.timedelta(days=30)).isoformat()
    tasks = [dict(r) for r in conn.execute(
        "SELECT t.id, p.slug project, t.titel, t.blok, t.status, t.deadline, t.eigenaar, t.prioriteit, "
        "t.afgerond, t.wacht_tot, t.beschrijving, t.bron FROM tasks t JOIN projects p ON p.id=t.project_id "
        "WHERE t.status IN ('open','bezig','wacht') OR (t.status='klaar' AND t.afgerond>=?) "
        "ORDER BY p.volgorde, t.blok, t.id", (recent,))]
    apps = [dict(r) for r in conn.execute(
        "SELECT id, werkgever, functie, plaats, spoor, fase, sluitingsdatum, volgende_actie, te_bevestigen, "
        "verstuurd_op, opvolgen_op FROM applications ORDER BY fase, werkgever")]
    pending = [dict(id=r["id"], tekst=r["tekst"]) for r in conn.execute(
        "SELECT id, tekst FROM inbox WHERE status='open' ORDER BY id")]
    failed = [dict(tekst=r["tekst"], resultaat=r["resultaat"]) for r in conn.execute(
        "SELECT tekst, resultaat FROM inbox WHERE status='mislukt' AND verwerkt>=? ORDER BY id", (recent,))]
    start, end = month_bounds(today)
    month = {
        "afgerond": conn.execute("SELECT COUNT(*) FROM tasks WHERE status='klaar' AND afgerond>=? AND afgerond<?",
                                 (start, end)).fetchone()[0],
        "nieuw": conn.execute("SELECT COUNT(*) FROM tasks WHERE bron IN ('dashboard','inbox') AND aangemaakt>=? "
                              "AND aangemaakt<?", (start, end)).fetchone()[0],
        "gesprekken": conn.execute("SELECT COUNT(*) FROM events WHERE soort='application_phase' AND "
                                   "json_extract(details,'$.naar')='gesprek' AND tijd>=? AND tijd<?",
                                   (start, end)).fetchone()[0],
    }
    week = week_data(conn, today)
    data = {"gegenereerd": dt.datetime.now().isoformat(timespec="seconds"), "maand": month,
            "focus": focus_signals(conn, today), "week": [week["week"], week["jaar"]],
            "projecten": projects, "taken": tasks, "sollicitaties": apps,
            "inbox_open": pending, "inbox_mislukt": failed}
    return {"json": data, "status_md": render_status(data, today),
            "week": {"week": week["week"], "jaar": week["jaar"], "md": render_week(week)}}


def render_status(data: dict, today: dt.date) -> str:
    names = {p["slug"]: p["naam"] for p in data["projecten"]}
    out = ["# Dashboard — Status", "",
           f"Automatisch gemaakt door het dashboard op {data['gegenereerd'].replace('T', ' ')}. "
           "Niet bewerken: wijzigingen gaan via [[Dashboard — Inbox]]. "
           "Taak-ID's (#12) gebruik je in de inbox.", "",
           *([f"Deze week: [[Dashboard — Week {data['week'][0]:02d} ({data['week'][1]})]]", ""] if data.get("week") else []),
           "## Deze maand", "",
           f"- Taken afgerond: {data['maand']['afgerond']} (nieuw erbij: {data['maand']['nieuw']})",
           f"- Sollicitatiegesprekken: {data['maand']['gesprekken']}", "",
           "## Projecten", "", "| Project | Status | Open | Klaar | Mijlpaal |", "|---|---|---:|---:|---|"]
    for p in data["projecten"]:
        if p["status"] in ("focus", "actief"):
            mp = (p["mijlpaal"] or "").replace("|", "/")
            if p["mijlpaal_datum"]:
                mp += f" ({p['mijlpaal_datum']})"
            out.append(f"| {p['naam']} | {p['status']} | {p['open']} | {p['klaar']} | {mp} |")
    other = [f"{p['naam']} ({p['status']})" for p in data["projecten"] if p["status"] not in ("focus", "actief")]
    if other:
        out += ["", "Overige projecten: " + ", ".join(other) + "."]
    claude = [t for t in data["taken"] if t["eigenaar"] == "Claude" and t["status"] in ("open", "bezig")]
    out += ["", "## Werk voor Claude", "",
            "Open taken met eigenaar Claude. Pak er een op als Pascal daarom vraagt; meld het resultaat met "
            "`klaar #id` in [[Dashboard — Inbox]]. De bronnotitie heeft de context.", ""]
    for t in claude:
        out.append(f"- #{t['id']} **{t['titel']}** · {names.get(t['project'], t['project'])}"
                   + (f" · {t['blok']}" if t["blok"] else "") + (f" · deadline {t['deadline']}" if t["deadline"] else "")
                   + (" · bezig" if t["status"] == "bezig" else ""))
        if t.get("bron") and t["bron"].endswith(".md"):
            out.append(f"  - Bron: [[{t['bron'][:-3].split('/')[-1]}]]")
        if t.get("beschrijving"):
            out += [f"  - {line.lstrip('- ').strip()}" for line in t["beschrijving"].splitlines() if line.strip()]
    if not claude:
        out.append("- Geen taken voor Claude.")
    f = data.get("focus") or {}
    if f.get("te_veel") or f.get("stil"):
        out += ["", "## Signalen", ""]
        if f.get("te_veel"):
            out.append(f"- {len(f['focus'])} projecten in focus ({', '.join(f['focus'])}); afgesproken maximum is "
                       f"{f['max_focus']}.")
        for q in f.get("stil", []):
            out.append(f"- {q['naam']} ({q['status']}): "
                       + (f"{q['dagen']} dagen geen activiteit." if q["dagen"] is not None else "nog geen activiteit."))
    horizon = (today + dt.timedelta(days=14)).isoformat()
    soon = sorted((t for t in data["taken"] if t["status"] != "klaar" and t["deadline"] and t["deadline"] <= horizon),
                  key=lambda t: t["deadline"])
    out += ["", "## Deadlines komende 14 dagen", ""]
    out += [f"- #{t['id']} {t['deadline']}{' (te laat)' if t['deadline'] < today.isoformat() else ''} · "
            f"{names.get(t['project'], t['project'])} · {t['titel']}" for t in soon] or ["- Geen."]
    out += ["", "## Open taken", ""]
    current = None
    for t in data["taken"]:
        if t["status"] == "klaar":
            continue
        if t["project"] != current:
            current = t["project"]
            out += ([""] if out[-1] else []) + [f"### {names.get(current, current)}", ""]
        meta = [x for x in (t["blok"], t["status"] if t["status"] != "open" else None,
                            f"deadline {t['deadline']}" if t["deadline"] else None,
                            "Claude" if t["eigenaar"] == "Claude" else None) if x]
        out.append(f"- #{t['id']} {t['titel']}" + (f" — {' · '.join(meta)}" if meta else ""))
    done = [t for t in data["taken"] if t["status"] == "klaar"]
    if done:
        out += ["", "## Afgerond (laatste 30 dagen)", ""]
        out += [f"- #{t['id']} {names.get(t['project'], t['project'])} · {t['titel']}" for t in done]
    out += ["", "## Sollicitaties", ""]
    for ph in PHASES:
        rows = [a for a in data["sollicitaties"] if a["fase"] == ph]
        if rows:
            out.append(f"- **{PHASE_LABEL[ph]}** ({len(rows)}): " + ", ".join(
                a["werkgever"] + (" (bevestigen)" if a["te_bevestigen"] else "") for a in rows))
    out += ["", "## Inbox", ""]
    out += [f"- Wacht op akkoord: {i['tekst']}" for i in data["inbox_open"]] or ["- Niets in behandeling."]
    out += [f"- Mislukt: {i['tekst']} ({i['resultaat']})" for i in data["inbox_mislukt"]]
    return "\n".join(out) + "\n"
