"""Import tasks and applications from the vault. Reads the vault, never writes to it."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from . import markdown as md
from .config import Config
from .seed import EXTRA_APPLICATIONS


@dataclass
class Plan:
    tasks: list[dict] = field(default_factory=list)
    applications: list[dict] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)   # per task source: counts
    warnings: list[str] = field(default_factory=list)


def _key(*parts: str) -> str:
    return hashlib.sha1("::".join(parts).encode("utf-8")).hexdigest()[:16]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def read_note(vault: Path, rel: str) -> str | None:
    p = vault / rel
    if not p.is_file():
        return None
    return p.read_text(encoding="utf-8-sig", errors="replace")


# ------------------------------------------------------------------ tasks

def plan_tasks(cfg: Config, today: dt.date, plan: Plan) -> None:
    for src in cfg.takenbronnen:
        text = read_note(cfg.vault, src.notitie)
        info = {"project": src.project, "notitie": src.notitie, "sectie": src.sectie,
                "verwacht": src.verwacht, "gevonden": False, "open": 0, "klaar": 0, "overig": 0}
        plan.sources.append(info)
        if text is None:
            if not src.optioneel:
                plan.warnings.append(f"Notitie niet gevonden: {src.notitie}")
            continue
        info["gevonden"] = True
        boxes = md.parse_checkboxes(text, section=src.sectie)
        if src.sectie and not boxes and not src.optioneel:
            plan.warnings.append(f"Geen taken onder kop '{src.sectie}' in {src.notitie}")
        seen: dict[str, int] = {}
        for cb in boxes:
            if cb.status in ("klaar", "geschrapt"):
                info["klaar"] += 1
                continue
            info["open"] += 1
            blok = " › ".join(cb.headings) or None
            base = _key(src.notitie, blok or "", _norm(cb.text))
            seen[base] = seen.get(base, 0) + 1
            sleutel = base if seen[base] == 1 else f"{base}-{seen[base]}"
            desc = []
            if cb.parent:
                desc.append(f"Subtaak van: {cb.parent}")
            desc += [f"- {d}" for d in cb.details]
            deadline = md.find_date(" ".join([cb.text] + cb.details), today)
            plan.tasks.append({
                "project": src.project,
                "titel": cb.text,
                "beschrijving": "\n".join(desc) or None,
                "blok": blok,
                "status": cb.status,
                "deadline": deadline.isoformat() if deadline else None,
                "bron": src.notitie,
                "bron_regel": cb.line,
                "bron_sleutel": sleutel,
                "eigenaar": "Pascal",
            })
        if src.verwacht is not None and info["open"] + info["klaar"] != src.verwacht:
            plan.warnings.append(
                f"{src.notitie}: {info['open']} open + {info['klaar']} klaar gevonden, "
                f"handoff noemde {src.verwacht} taken. Even nakijken in het voorbeeld."
            )


# ----------------------------------------------------------- applications

COLUMN_HINTS = [
    ("vacature", ("vacature", "functie", "rol")),
    ("werkgever", ("werkgever", "bedrijf", "organisatie")),
    ("plaats", ("plaats", "locatie", "stad")),
    ("brief", ("brief", "motivatie")),
    ("cv", ("cv",)),
    ("status", ("status", "fase", "stand")),
    ("aandacht", ("aandacht", "actie", "volgende", "opmerking", "notitie")),
    ("sluiting", ("sluit", "deadline", "uiterlijk")),
    ("contact", ("contact",)),
    ("spoor", ("spoor", "richting")),
    ("link", ("link", "url")),
]

PHASE_RULES = [
    ("afgewezen", ("afgewezen", "afwijzing", "niet door", "helaas")),
    ("aanbod", ("aanbod", "aangenomen", "contract")),
    ("gesprek", ("gesprek", "uitnodiging", "interview", "kennismaking")),
    ("reactie", ("reactie", "gebeld", "teruggemaild", "ontvangstbevestiging")),
    ("vervallen", ("vervallen", "verlopen", "gesloten", "ingetrokken", "niet versturen")),
    ("te_doen", ("nog niet", "concept", "te versturen", "klaar om", "nog doen", "todo")),
    ("verstuurd", ("verstuurd", "verzonden", "ingediend", "gesolliciteerd", "solliciteerd")),
]

TRACK_RULES = [
    ("marketing/SEA", ("marketing", "sea", "seo", "sem", "crm", "content", "online",
                       "e-commerce", "ecommerce", "campagne", "google ads", "social", "communicatie")),
    ("techniek/handwerk", ("techn", "monteur", "onderhoud", "metaal", "werkplaats", "productie",
                           "operator", "garage", "installat", "elektr", "mechani", "recycling",
                           "telecom", "lasser", "magazijn", "logistiek")),
]


def guess_phase(text: str) -> str:
    t = text.lower()
    for phase, words in PHASE_RULES:
        if any(w in t for w in words):
            return phase
    return "te_doen"


def guess_track(text: str) -> str:
    t = text.lower()
    for track, words in TRACK_RULES:
        if any(re.search(rf"\b{re.escape(w)}", t) for w in words):
            return track
    return "overig"


def _map_columns(headers: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, h in enumerate(headers):
        hl = md.plain(h).lower()
        for name, hints in COLUMN_HINTS:
            if name not in mapping and any(x in hl for x in hints):
                mapping[name] = idx
                break
    return mapping


COMPANY_MARKERS = re.compile(
    r"\b(b\.?v\.?|n\.?v\.?|group|groep|holding|people|techniek|recycling|kringloop)\b", re.I)


def _looks_like_company(text: str) -> bool:
    t = _norm(text)
    if any(_norm(e["werkgever"]) == t for e in EXTRA_APPLICATIONS):
        return True
    return bool(COMPANY_MARKERS.search(text))


def split_vacancy(text: str) -> tuple[str, str | None, str | None]:
    """'Functie — Werkgever, Plaats' / 'Functie bij Werkgever (Plaats)' -> (werkgever, functie, plaats)."""
    t = md.plain(text)
    plaats = None
    m = re.search(r"\(([^)]+)\)\s*$", t)
    if m:
        plaats, t = m[1].strip(), t[: m.start()].strip()
    parts = re.split(r"\s+[—–-]\s+|\s+bij\s+", t, maxsplit=1)
    if len(parts) == 2:
        functie, werkgever = parts[0].strip(), parts[1].strip()
        # 'Werkgever — Functie' also occurs: swap when the first part looks like a company.
        if _looks_like_company(functie) and not _looks_like_company(werkgever):
            functie, werkgever = werkgever, functie
    else:
        functie, werkgever = None, t
    if plaats is None and "," in werkgever:
        werkgever, plaats = (s.strip() for s in werkgever.rsplit(",", 1))
    return werkgever, functie, plaats


def plan_applications(cfg: Config, today: dt.date, plan: Plan) -> None:
    if cfg.sollicitaties:
        text = read_note(cfg.vault, cfg.sollicitaties)
        if text is None:
            plan.warnings.append(f"Sollicitatienotitie niet gevonden: {cfg.sollicitaties}")
        else:
            tables = [t for t in md.parse_tables(text)
                      if {"vacature", "werkgever"} & set(_map_columns(t["headers"]))]
            if not tables:
                plan.warnings.append("Geen tabel met een kolom 'Vacature' of 'Werkgever' gevonden "
                                     "in de sollicitatienotitie.")
            for table in tables:
                cols = _map_columns(table["headers"])

                def cell(row, name):
                    i = cols.get(name)
                    return row[i] if i is not None and i < len(row) else ""

                for row in table["rows"]:
                    if not any(c.strip() for c in row):
                        continue
                    raw_vac = cell(row, "vacature")
                    if cols.get("werkgever") is not None:
                        werkgever = md.plain(cell(row, "werkgever"))
                        functie = md.plain(raw_vac) or None
                        plaats = None
                    else:
                        werkgever, functie, plaats = split_vacancy(raw_vac)
                    if cell(row, "plaats"):
                        plaats = md.plain(cell(row, "plaats"))
                    if not werkgever:
                        continue
                    status_txt = md.plain(cell(row, "status"))
                    sluit = md.find_date(cell(row, "sluiting"), today) if cell(row, "sluiting") else None
                    if sluit is None:
                        m = re.search(r"sluit\w*[^|]*", cell(row, "aandacht") + " " + status_txt, re.I)
                        sluit = md.find_date(m[0], today) if m else None
                    spoor_cell = md.plain(cell(row, "spoor"))
                    track_src = spoor_cell or f"{functie or ''} {werkgever}"
                    notes = [f"Bronrij: {' | '.join(md.plain(c) for c in row)}"]
                    if status_txt:
                        notes.insert(0, f"Status in vault: {status_txt}")
                    if table["headings"]:
                        notes.append(f"Sectie: {' › '.join(table['headings'])}")
                    fase = guess_phase(status_txt)
                    sent = md.find_date(status_txt, today) if fase == "verstuurd" else None
                    plan.applications.append({
                        "verstuurd_op": sent.isoformat() if sent else None,
                        "opvolgen_op": (sent + dt.timedelta(days=7)).isoformat() if sent else None,
                        "werkgever": werkgever,
                        "functie": functie,
                        "plaats": plaats,
                        "spoor": guess_track(track_src),
                        "fase": fase,
                        "vacature_link": md.first_link(raw_vac) or md.first_link(cell(row, "link")),
                        "brief_link": md.first_link(cell(row, "brief")) or (md.plain(cell(row, "brief")) or None),
                        "cv_bestand": md.first_link(cell(row, "cv")) or (md.plain(cell(row, "cv")) or None),
                        "sluitingsdatum": sluit.isoformat() if sluit else None,
                        "contactpersoon": md.plain(cell(row, "contact")) or None,
                        "volgende_actie": md.plain(cell(row, "aandacht")) or None,
                        "notities": "\n".join(notes),
                        "te_bevestigen": 0,
                        "bron": cfg.sollicitaties,
                        "bron_sleutel": _key("sollicitatie", _norm(werkgever), _norm(functie or "")),
                    })

    known = {_norm(a["werkgever"]) for a in plan.applications}
    for extra in EXTRA_APPLICATIONS:
        if _norm(extra["werkgever"]) in known:
            continue
        functie = extra.get("functie")
        plan.applications.append({
            "werkgever": extra["werkgever"], "functie": functie, "plaats": extra.get("plaats"),
            "spoor": guess_track(f"{functie or ''} {extra['werkgever']}"),
            "fase": "te_doen", "vacature_link": None, "brief_link": None, "cv_bestand": None,
            "sluitingsdatum": None, "contactpersoon": None,
            "volgende_actie": "Bevestigen: is deze verstuurd?",
            "notities": "Uit Claude-artifacts (12 dec 2026), staat niet in de vaulttabel.",
            "te_bevestigen": 1, "bron": "artifacts 12 dec 2026",
            "bron_sleutel": _key("sollicitatie", _norm(extra["werkgever"]), _norm(functie or "")),
        })


def build_plan(cfg: Config, today: dt.date | None = None) -> Plan:
    today = today or dt.date.today()
    plan = Plan()
    if not cfg.vault.is_dir():
        plan.warnings.append(f"Vault niet gevonden: {cfg.vault}")
        return plan
    plan_tasks(cfg, today, plan)
    plan_applications(cfg, today, plan)
    return plan


# ------------------------------------------------------------------ apply

def apply(conn: sqlite3.Connection, plan: Plan) -> dict:
    """Insert what is new. Existing rows (same bron_sleutel) are left alone:
    after the first import the dashboard is the source of truth."""
    pid = {r["slug"]: r["id"] for r in conn.execute("SELECT id, slug FROM projects")}
    new_tasks = new_apps = 0
    for t in plan.tasks:
        row = {k: v for k, v in t.items() if k != "project"}
        row["project_id"] = pid[t["project"]]
        cols = ", ".join(row)
        cur = conn.execute(
            f"INSERT OR IGNORE INTO tasks ({cols}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()))
        if cur.rowcount:
            new_tasks += 1
            conn.execute("INSERT INTO events(soort, object_id, details) VALUES ('task_created', ?, ?)",
                         (cur.lastrowid, json.dumps({"bron": t["bron"]}, ensure_ascii=False)))
    for a in plan.applications:
        cols = ", ".join(a)
        cur = conn.execute(
            f"INSERT OR IGNORE INTO applications ({cols}) VALUES ({', '.join('?' * len(a))})",
            tuple(a.values()))
        new_apps += cur.rowcount
    summary = {"nieuwe_taken": new_tasks, "nieuwe_sollicitaties": new_apps}
    conn.execute("INSERT INTO events(soort, details) VALUES ('import', ?)", (json.dumps(summary),))
    conn.commit()
    return summary
