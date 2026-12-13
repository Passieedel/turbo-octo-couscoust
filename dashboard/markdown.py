"""Read-only parsing of Obsidian notes: checkboxes, headings, dates and tables."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

MONTHS = {
    "januari": 1, "jan": 1,
    "februari": 2, "feb": 2,
    "maart": 3, "mrt": 3, "maa": 3,
    "april": 4, "apr": 4,
    "mei": 5,
    "juni": 6, "jun": 6,
    "juli": 7, "jul": 7,
    "augustus": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9,
    "oktober": 10, "okt": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))
DUTCH_DATE = re.compile(rf"\b(\d{{1,2}})\s+({_MONTH_RE})\b\.?(?:\s+(20\d\d))?", re.IGNORECASE)
ISO_DATE = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")

CHECKBOX = re.compile(r"^(?P<indent>[ \t]*)[-*+]\s+\[(?P<mark>.)\]\s+(?P<text>.*)$")
BULLET = re.compile(r"^(?P<indent>[ \t]*)(?:[-*+]|\d+\.)\s+(?P<text>.*)$")
HEADING = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<text>.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
AUTOLINKS_START = re.compile(r"<!--\s*auto-links", re.IGNORECASE)
AUTOLINKS_END = re.compile(r"<!--\s*/\s*auto-links|<!--\s*end\s*auto-links", re.IGNORECASE)

# Checkbox marks: Obsidian default + common "Tasks"/theme conventions.
MARK_STATUS = {" ": "open", "/": "bezig", "x": "klaar", "X": "klaar", "-": "geschrapt", ">": "wacht"}


def find_date(text: str, today: dt.date) -> dt.date | None:
    """First date in the text. Dates without a year land within [-3, +9] months of today."""
    m = ISO_DATE.search(text)
    if m:
        try:
            return dt.date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            pass
    for m in DUTCH_DATE.finditer(text):
        day, month = int(m[1]), MONTHS[m[2].lower()]
        try:
            if m[3]:
                return dt.date(int(m[3]), month, day)
            for year in (today.year - 1, today.year, today.year + 1):
                d = dt.date(year, month, day)
                if today - dt.timedelta(days=92) <= d <= today + dt.timedelta(days=275):
                    return d
        except ValueError:
            continue
    return None


def _indent_width(s: str) -> int:
    return len(s.replace("\t", "    "))


@dataclass
class Checkbox:
    text: str
    status: str              # open/bezig/klaar/geschrapt/wacht
    line: int                # 1-based
    headings: list[str]      # heading path, level >= 2
    indent: int
    parent: str | None = None
    details: list[str] = field(default_factory=list)


def iter_lines(text: str):
    """Yield (lineno, line) skipping frontmatter, code fences and the auto-links block."""
    lines = text.splitlines()
    i = 0
    if lines and lines[0].strip() == "---":
        for j in range(1, len(lines)):
            if lines[j].strip() == "---":
                i = j + 1
                break
    in_fence = in_autolinks = False
    for n in range(i, len(lines)):
        line = lines[n]
        if in_autolinks:
            if AUTOLINKS_END.search(line):
                in_autolinks = False
            continue
        if AUTOLINKS_START.search(line) and not AUTOLINKS_END.search(line):
            in_autolinks = True
            continue
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        yield n + 1, line


def parse_checkboxes(text: str, section: str | None = None) -> list[Checkbox]:
    """All checkboxes in a note, with their heading path.

    section: only keep checkboxes under a heading whose text contains this string
    (case-insensitive), including its sub-headings.
    """
    result: list[Checkbox] = []
    heading_stack: list[tuple[int, str]] = []
    section_level: int | None = None
    in_section = section is None
    open_stack: list[Checkbox] = []  # for nesting / detail lines

    for lineno, line in iter_lines(text):
        h = HEADING.match(line)
        if h:
            level = len(h["hashes"])
            title = h["text"].strip()
            heading_stack = [(lv, t) for lv, t in heading_stack if lv < level] + [(level, title)]
            open_stack = []
            if section is not None:
                if section_level is not None and level <= section_level:
                    in_section, section_level = False, None
                if section.lower() in title.lower():
                    in_section, section_level = True, level
            continue
        if not in_section:
            continue
        c = CHECKBOX.match(line)
        if c:
            indent = _indent_width(c["indent"])
            while open_stack and open_stack[-1].indent >= indent:
                open_stack.pop()
            cb = Checkbox(
                text=c["text"].strip(),
                status=MARK_STATUS.get(c["mark"], "open"),
                line=lineno,
                headings=[t for lv, t in heading_stack if lv >= 2],
                indent=indent,
                parent=open_stack[-1].text if open_stack else None,
            )
            result.append(cb)
            open_stack.append(cb)
            continue
        b = BULLET.match(line)
        if b and open_stack:
            indent = _indent_width(b["indent"])
            while open_stack and open_stack[-1].indent >= indent:
                open_stack.pop()
            if open_stack:
                open_stack[-1].details.append(b["text"].strip())
            continue
        if not line.strip():
            continue
        # plain paragraph text ends the current list
        if not line.startswith((" ", "\t")):
            open_stack = []
    return result


def count_checkboxes(text: str) -> tuple[int, int]:
    """(open, done) checkboxes in a note; 'bezig'/'wacht' count as open, 'geschrapt' as done."""
    open_n = done_n = 0
    for _, line in iter_lines(text):
        c = CHECKBOX.match(line)
        if not c:
            continue
        if MARK_STATUS.get(c["mark"], "open") in ("klaar", "geschrapt"):
            done_n += 1
        else:
            open_n += 1
    return open_n, done_n


# ---------------------------------------------------------------- tables

def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    # split on | that is not escaped and not inside [[...]] (wikilink alias uses |)
    cells, buf, depth, i = [], [], 0, 0
    while i < len(s):
        ch = s[i]
        if s.startswith("[[", i):
            depth += 1; buf.append("[["); i += 2; continue
        if s.startswith("]]", i) and depth:
            depth -= 1; buf.append("]]"); i += 2; continue
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            buf.append("|"); i += 2; continue
        if ch == "|" and not depth:
            cells.append("".join(buf).strip()); buf = []; i += 1; continue
        buf.append(ch); i += 1
    cells.append("".join(buf).strip())
    return cells


def parse_tables(text: str) -> list[dict]:
    """All pipe tables: [{'headers': [...], 'rows': [[...]], 'line': n, 'headings': [...]}]."""
    tables = []
    lines = list(iter_lines(text))
    heading_stack: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        lineno, line = lines[i]
        h = HEADING.match(line)
        if h:
            level = len(h["hashes"])
            heading_stack = [(lv, t) for lv, t in heading_stack if lv < level] + [(level, h["text"].strip())]
        if (line.strip().startswith("|") and i + 1 < len(lines)
                and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1][1])):
            headers = _split_row(line)
            rows = []
            j = i + 2
            while j < len(lines) and lines[j][1].strip().startswith("|"):
                rows.append(_split_row(lines[j][1]))
                j += 1
            tables.append({"headers": headers, "rows": rows, "line": lineno,
                           "headings": [t for lv, t in heading_stack if lv >= 2]})
            i = j
            continue
        i += 1
    return tables


MD_LINK = re.compile(r"\[([^\]]+)\]\((\S+?)\)")
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")


def plain(text: str) -> str:
    """Markdown cell to plain text: links to their label, emphasis stripped."""
    text = MD_LINK.sub(r"\1", text)
    text = WIKILINK.sub(lambda m: m[2] or m[1], text)
    text = re.sub(r"(\*\*|__|\*|_|`)", "", text)
    text = text.replace("<br>", " ").replace("<br/>", " ")
    return re.sub(r"\s+", " ", text).strip()


def first_link(text: str) -> str | None:
    m = MD_LINK.search(text)
    if m:
        return m[2]
    m = WIKILINK.search(text)
    if m:
        return f"[[{m[1]}]]"
    m = re.search(r"https?://\S+", text)
    return m[0] if m else None
