"""Checkbox report over the whole vault (read-only) and the HTML import preview."""
from __future__ import annotations

import datetime as dt
import html
from collections import defaultdict
from pathlib import Path

from . import markdown as md
from .config import Config
from .importer import Plan
from .seed import PROJECTS

PHASES = ["te_doen", "verstuurd", "reactie", "gesprek", "aanbod", "afgewezen", "vervallen"]
PHASE_LABEL = {"te_doen": "te doen", "verstuurd": "verstuurd", "reactie": "reactie",
               "gesprek": "gesprek", "aanbod": "aanbod", "afgewezen": "afgewezen",
               "vervallen": "vervallen"}


def checkbox_report(cfg: Config) -> dict:
    """Open/done checkboxes per top folder and per note. Marks notes that are a task source."""
    sources = defaultdict(list)
    for s in cfg.takenbronnen:
        sources[s.notitie].append(s.sectie)
    folders: dict[str, dict] = {}
    total_open = total_done = 0
    if not cfg.vault.is_dir():
        return {"folders": {}, "open": 0, "klaar": 0}
    for path in sorted(cfg.vault.rglob("*.md")):
        rel = path.relative_to(cfg.vault)
        if any(part in cfg.rapport_uitsluiten for part in rel.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        o, d = md.count_checkboxes(text)
        if not (o or d):
            continue
        top = rel.parts[0] if len(rel.parts) > 1 else "(hoofdmap)"
        f = folders.setdefault(top, {"open": 0, "klaar": 0, "notities": [], "alleen_totaal":
                                     top in cfg.rapport_alleen_totaal})
        f["open"] += o
        f["klaar"] += d
        total_open += o
        total_done += d
        key = rel.as_posix()
        if key in sources:
            soort = "deels takenbron" if all(sources[key]) else "takenbron"
        else:
            soort = ""
        f["notities"].append({"pad": key, "open": o, "klaar": d, "soort": soort})
    for f in folders.values():
        f["notities"].sort(key=lambda n: -n["open"])
    return {"folders": dict(sorted(folders.items(), key=lambda kv: -kv[1]["open"])),
            "open": total_open, "klaar": total_done}


# --------------------------------------------------------------- HTML

CSS = """
:root{--bg:#0b0d10;--panel:#12161b;--line:#222a33;--text:#e6edf3;--muted:#8b98a5;--accent:#22d3ee;--warn:#fbbf24}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.5 Manrope,"Segoe UI",system-ui,sans-serif}
main{max-width:1100px;margin:0 auto;padding:32px 20px 80px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:40px 0 12px;color:var(--accent)}
h3{font-size:16px;margin:24px 0 8px}.muted{color:var(--muted)}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px}
.card .n{font-size:28px;font-weight:700;font-variant-numeric:tabular-nums}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:13px}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
.warn{background:#2a2110;border:1px solid #5c4614;color:var(--warn);border-radius:10px;padding:10px 14px;margin:6px 0}
.tag{display:inline-block;font-size:12px;padding:1px 8px;border-radius:99px;border:1px solid var(--line);color:var(--muted)}
.tag.acc{color:var(--accent);border-color:#155e6b}.tag.warn{color:var(--warn);border-color:#5c4614;background:none;padding:1px 8px;margin:0}
details{margin:8px 0}summary{cursor:pointer}
.small{font-size:13px}
"""


def _e(s) -> str:
    return html.escape("" if s is None else str(s))


def render_preview(cfg: Config, plan: Plan, report: dict, *, applied: dict | None, today: dt.date) -> str:
    names = {p["slug"]: p["naam"] for p in PROJECTS}
    out: list[str] = []
    w = out.append
    w(f"<!DOCTYPE html><html lang='nl'><head><meta charset='utf-8'>"
      f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
      f"<title>Importvoorbeeld — Projectdashboard</title><style>{CSS}</style></head><body><main>")
    w("<h1>Importvoorbeeld</h1>")
    mode = ("Opgeslagen in de database: " + _e(applied)) if applied else \
        "Proefdraai: er is niets opgeslagen en niets in de vault aangepast."
    w(f"<p class='muted'>Vault: {_e(cfg.vault)} · {today:%d-%m-%Y} · {mode}</p>")

    with_deadline = sum(1 for t in plan.tasks if t["deadline"])
    unconfirmed = sum(a["te_bevestigen"] for a in plan.applications)
    w("<div class='cards'>")
    for n, label in [(len(plan.tasks), "open taken te importeren"),
                     (with_deadline, "daarvan met deadline"),
                     (len(plan.applications), "sollicitaties"),
                     (unconfirmed, "sollicitaties te bevestigen"),
                     (report["open"], "open checkboxes in de hele vault"),
                     (report["open"] - len(plan.tasks), "overige open checkboxes")]:
        w(f"<div class='card'><div class='n'>{n}</div><div class='muted small'>{label}</div></div>")
    w("</div>")

    if plan.warnings:
        w("<h2>Waarschuwingen</h2>")
        for m in plan.warnings:
            w(f"<div class='warn'>{_e(m)}</div>")

    # --- sources
    w("<h2>Takenbronnen</h2><table><tr><th>Project</th><th>Notitie</th>"
      "<th class='num'>Open</th><th class='num'>Klaar</th><th class='num'>Handoff</th></tr>")
    for s in plan.sources:
        note = _e(s["notitie"]) + (f" <span class='tag'>sectie: {_e(s['sectie'])}</span>" if s["sectie"] else "")
        if not s["gevonden"]:
            note += " <span class='tag warn'>niet gevonden</span>"
        w(f"<tr><td>{_e(names.get(s['project'], s['project']))}</td><td class='small'>{note}</td>"
          f"<td class='num'>{s['open']}</td><td class='num'>{s['klaar']}</td>"
          f"<td class='num'>{_e(s['verwacht'] or '—')}</td></tr>")
    w("</table>")

    # --- tasks per project / block
    w("<h2>Taken per project</h2>")
    by_project: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for t in plan.tasks:
        by_project[t["project"]][t["blok"] or "(geen kop)"].append(t)
    for slug, blocks in by_project.items():
        n = sum(len(v) for v in blocks.values())
        w(f"<details open><summary><b>{_e(names.get(slug, slug))}</b> "
          f"<span class='muted'>· {n} taken · {len(blocks)} blokken</span></summary>")
        for blok, tasks in blocks.items():
            w(f"<h3>{_e(blok)}</h3><table><tr><th>Taak</th><th>Deadline</th><th>Status</th>"
              f"<th class='num'>Regel</th></tr>")
            for t in tasks:
                desc = f"<div class='muted small'>{_e(t['beschrijving']).replace(chr(10), '<br>')}</div>" \
                    if t["beschrijving"] else ""
                w(f"<tr><td>{_e(t['titel'])}{desc}</td><td>{_e(t['deadline'] or '')}</td>"
                  f"<td>{_e(t['status'])}</td><td class='num'>{t['bron_regel']}</td></tr>")
            w("</table>")
        w("</details>")

    # --- applications
    w("<h2>Sollicitaties</h2>")
    counts = defaultdict(int)
    tracks = defaultdict(int)
    for a in plan.applications:
        counts[a["fase"]] += 1
        tracks[a["spoor"]] += 1
    w("<p>" + " · ".join(f"{PHASE_LABEL[p]}: <b>{counts[p]}</b>" for p in PHASES) + "</p>")
    w("<p class='muted'>Per spoor: " + " · ".join(f"{_e(k)}: <b>{v}</b>" for k, v in sorted(tracks.items())) + "</p>")
    w("<table><tr><th>Werkgever</th><th>Functie</th><th>Plaats</th><th>Spoor</th><th>Fase</th>"
      "<th>Volgende actie</th></tr>")
    for a in sorted(plan.applications, key=lambda a: (PHASES.index(a["fase"]), a["werkgever"].lower())):
        flag = " <span class='tag warn'>bevestigen</span>" if a["te_bevestigen"] else ""
        w(f"<tr><td>{_e(a['werkgever'])}{flag}</td><td>{_e(a['functie'] or '')}</td>"
          f"<td>{_e(a['plaats'] or '')}</td><td>{_e(a['spoor'])}</td><td>{PHASE_LABEL[a['fase']]}</td>"
          f"<td class='small'>{_e(a['volgende_actie'] or '')}</td></tr>")
    w("</table>")

    # --- checkbox report
    w("<h2>Overige checkboxes in de vault</h2>")
    w("<p class='muted'>Alleen een telling. Er wordt niets geïmporteerd of aangepast; "
      "kies per map: importeren of archiveren als 'niet meer relevant'.</p>")
    w("<table><tr><th>Map</th><th class='num'>Open</th><th class='num'>Klaar</th>"
      "<th class='num'>Notities</th></tr>")
    for name, f in report["folders"].items():
        w(f"<tr><td>{_e(name)}</td><td class='num'>{f['open']}</td><td class='num'>{f['klaar']}</td>"
          f"<td class='num'>{len(f['notities'])}</td></tr>")
    w(f"<tr><th>Totaal</th><th class='num'>{report['open']}</th><th class='num'>{report['klaar']}</th><th></th></tr>")
    w("</table>")
    for name, f in report["folders"].items():
        if f["alleen_totaal"]:
            w(f"<details><summary>{_e(name)} <span class='muted'>· alleen totaal, "
              f"blijft buiten het dashboard</span></summary></details>")
            continue
        w(f"<details><summary>{_e(name)} <span class='muted'>· {f['open']} open in "
          f"{len(f['notities'])} notities</span></summary><table><tr><th>Notitie</th>"
          f"<th class='num'>Open</th><th class='num'>Klaar</th></tr>")
        for n in f["notities"]:
            tag = f" <span class='tag acc'>{_e(n['soort'])}</span>" if n["soort"] else ""
            w(f"<tr><td class='small'>{_e(n['pad'])}{tag}</td><td class='num'>{n['open']}</td>"
              f"<td class='num'>{n['klaar']}</td></tr>")
        w("</table></details>")
    w("</main></body></html>")
    return "\n".join(out)


def write_report_markdown(report: dict, path: Path) -> None:
    """Same checkbox report as plain Markdown (handy to paste into a chat)."""
    lines = ["# Checkbox-rapport vault", "",
             f"Totaal: {report['open']} open, {report['klaar']} afgevinkt.", "",
             "| Map | Open | Klaar | Notities |", "|---|---:|---:|---:|"]
    for name, f in report["folders"].items():
        lines.append(f"| {name} | {f['open']} | {f['klaar']} | {len(f['notities'])} |")
    for name, f in report["folders"].items():
        if f["alleen_totaal"]:
            continue
        lines += ["", f"## {name}", "", "| Notitie | Open | Klaar | |", "|---|---:|---:|---|"]
        for n in f["notities"]:
            lines.append(f"| {n['pad']} | {n['open']} | {n['klaar']} | {n['soort']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
