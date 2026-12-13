"""Writing to the vault: only inside the dashboard folder (default 06 Systemen/Dashboard).

- Dashboard — Status.md : regenerated on every sync (body only; frontmatter 'aangemaakt'
  and any <!-- auto-links --> block are kept).
- tasks.json            : machine-readable export for Claude in the chat.
- Dashboard — Week NN (JJJJ).md : the current week's overview, rewritten until the week ends;
  earlier weeks are left alone.
- Dashboard — Inbox.md  : Claude/Pascal write one change per line under '## Wijzigingen';
  sync sends those lines to the dashboard and removes exactly those lines.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path

from . import markdown as md

STATUS_NOTE = "Dashboard — Status.md"
INBOX_NOTE = "Dashboard — Inbox.md"
TASKS_JSON = "tasks.json"
INBOX_HEADING = "## Wijzigingen"

INBOX_HELP = """# Dashboard — Inbox

Schrijf hier wijzigingen voor het projectdashboard, één per regel onder **Wijzigingen**.
Bij de volgende sync worden ze opgehaald en hier weggehaald; in het dashboard voer je ze
met één klik door (scherm Inbox). Taak-ID's staan in [[Dashboard — Status]] en `tasks.json`.

Opdrachten (hoofdletters maken niet uit):

| Opdracht | Voorbeeld |
|---|---|
| Taak afgerond | `klaar #12` |
| Status van een taak | `status #12 bezig` (open, bezig, wacht, klaar, geschrapt) |
| Deadline | `deadline #12 5 jan` |
| Eigenaar | `eigenaar #12 Claude` |
| Meerdere velden | `wijzig #12 \\| titel Nieuwe titel \\| deadline 2027-01-10 \\| blok Verkoop` |
| Nieuwe taak | `nieuw klaarkit: Productfoto's maken \\| deadline 20 dec \\| eigenaar Claude \\| blok Site` |
| Projectstatus | `project kanaallab gepauzeerd` |
| Mijlpaal | `mijlpaal klaarkit: Verkoop open 5 jan 2027` |
| Wachten tot (taak tijdelijk verbergen) | `wacht #12 6 jan` |
| Sollicitatie fase | `sollicitatie Garage TDI: verstuurd` |
| Sollicitatie actie | `sollicitatie Bencom Group: nabellen vrijdag` |
| Nieuwe sollicitatie | `sollicitatie nieuw: Werkgever \\| Functie \\| Plaats` |
| Opvolgdatum sollicitatie | `opvolgen Garage TDI: 20 dec` |

Staat in het dashboard (Inbox) "veilige opdrachten automatisch doorvoeren" aan, dan gaan afvinken,
bezig, nieuwe taken, wachten en opvolgdatums direct door. Schrappen, projectstatus en
sollicitatiefases wachten altijd op Pascal.

Een regel die geen opdracht is, komt als notitie in de inbox van het dashboard.
"""


def _frontmatter(title: str, aangemaakt: str, today: dt.date, tags: str = "[dashboard, systeem]") -> str:
    return (f"---\ntitle: {title}\ntype: systeem\nstatus: actief\naangemaakt: {aangemaakt}\n"
            f"bijgewerkt: {today.isoformat()}\ntags: {tags}\naliases: []\n---\n")


def _existing_created(text: str | None, today: dt.date) -> str:
    if text:
        m = re.search(r"^aangemaakt:\s*(\S+)", text, re.M)
        if m:
            return m[1]
    return today.isoformat()


def _autolinks_block(text: str | None) -> str:
    """The <!-- auto-links --> block exactly as it is (Pascal's linker owns it)."""
    if not text:
        return ""
    m = re.search(r"<!--\s*auto-links.*?(?:<!--\s*/\s*auto-links\s*-->|<!--\s*end\s*auto-links\s*-->|\Z)",
                  text, re.S | re.I)
    return m[0] if m else ""


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def week_note_name(week: int, year: int) -> str:
    return f"Dashboard — Week {week:02d} ({year}).md"


def _write_note(path: Path, title: str, body: str, today: dt.date, tags: str = "[dashboard, systeem]") -> None:
    """Regenerate a generated note's body; keep 'aangemaakt' and the auto-links block as they are."""
    old = path.read_text(encoding="utf-8") if path.exists() else None
    content = _frontmatter(title, _existing_created(old, today), today, tags) + "\n" + body
    block = _autolinks_block(old)
    if block:
        content = content.rstrip("\n") + "\n\n" + block + "\n"
    _write(path, content)


def write_export(folder: Path, export: dict, today: dt.date) -> list[Path]:
    status = folder / STATUS_NOTE
    _write_note(status, "Dashboard — Status", export["status_md"], today)
    tasks = folder / TASKS_JSON
    _write(tasks, json.dumps(export["json"], ensure_ascii=False, indent=2) + "\n")
    written = [status, tasks]
    week = export.get("week")
    if week:
        path = folder / week_note_name(week["week"], week["jaar"])
        _write_note(path, path.stem, week["md"], today, "[dashboard, weekoverzicht]")
        written.append(path)
    return written


def ensure_inbox(folder: Path, today: dt.date) -> Path:
    path = folder / INBOX_NOTE
    if not path.exists():
        _write(path, _frontmatter("Dashboard — Inbox", today.isoformat(), today) + "\n" + INBOX_HELP
               + f"\n{INBOX_HEADING}\n\n")
    return path


def read_inbox(path: Path) -> list[tuple[int, str]]:
    """(line index, text) of every list item under '## Wijzigingen'."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    visible = {n - 1 for n, _ in md.iter_lines("\n".join(lines))}  # outside code/frontmatter/auto-links
    out, inside = [], False
    for i, line in enumerate(lines):
        if i not in visible:
            continue
        if line.startswith("#"):
            inside = line.strip().lower() == INBOX_HEADING.lower()
            continue
        if inside and re.match(r"^\s*[-*+]\s+\S", line):
            text = re.sub(r"^\s*[-*+]\s+(\[.\]\s+)?", "", line).strip()
            if text:
                out.append((i, text))
    return out


def remove_lines(path: Path, items: list[tuple[int, str]], today: dt.date) -> None:
    """Remove the lines that were sent, if they are still unchanged; bump 'bijgewerkt'."""
    if not items:
        return
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    drop = set()
    for i, text in items:
        if i < len(lines) and text in lines[i]:
            drop.add(i)
    kept = [l for j, l in enumerate(lines) if j not in drop]
    content = "\n".join(kept) + "\n"
    content = re.sub(r"^bijgewerkt:.*$", f"bijgewerkt: {today.isoformat()}", content, count=1, flags=re.M)
    _write(path, content)
