"""SQLite schema and connection helpers."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS projects (
    id                 INTEGER PRIMARY KEY,
    slug               TEXT NOT NULL UNIQUE,
    naam               TEXT NOT NULL,
    wat                TEXT,
    status             TEXT NOT NULL DEFAULT 'actief'
                       CHECK (status IN ('focus','actief','gepauzeerd','idee','archief')),
    mijlpaal           TEXT,
    mijlpaal_datum     TEXT,           -- ISO date
    ouder_slug         TEXT,           -- e.g. HP-lore-animaties under youtube
    in_pms             INTEGER NOT NULL DEFAULT 0,
    vault_map          TEXT,           -- project folder in the vault (for last activity)
    links              TEXT,           -- JSON object: {"site": "...", "repo": "..."}
    laatste_activiteit TEXT,           -- ISO date
    notities           TEXT,
    volgorde           INTEGER NOT NULL DEFAULT 100,
    aangemaakt         TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    bijgewerkt         TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY,
    project_id   INTEGER NOT NULL REFERENCES projects(id),
    titel        TEXT NOT NULL,
    beschrijving TEXT,
    blok         TEXT,
    status       TEXT NOT NULL DEFAULT 'open'
                 CHECK (status IN ('open','bezig','wacht','klaar','geschrapt')),
    prioriteit   INTEGER,              -- 1 = hoog, 2 = normaal, 3 = laag
    deadline     TEXT,                 -- ISO date
    eigenaar     TEXT NOT NULL DEFAULT 'Pascal' CHECK (eigenaar IN ('Pascal','Claude')),
    bron         TEXT,                 -- vault-relative note path, 'dashboard' or 'inbox'
    bron_regel   INTEGER,              -- line number in the source note at import
    bron_sleutel TEXT UNIQUE,          -- stable key so re-imports do not duplicate
    aangemaakt   TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    afgerond     TEXT,
    bijgewerkt   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id);
CREATE INDEX IF NOT EXISTS idx_tasks_deadline ON tasks(deadline);

CREATE TABLE IF NOT EXISTS applications (
    id             INTEGER PRIMARY KEY,
    werkgever      TEXT NOT NULL,
    functie        TEXT,
    plaats         TEXT,
    spoor          TEXT NOT NULL DEFAULT 'overig'
                   CHECK (spoor IN ('marketing/SEA','techniek/handwerk','overig')),
    fase           TEXT NOT NULL DEFAULT 'te_doen'
                   CHECK (fase IN ('te_doen','verstuurd','reactie','gesprek',
                                   'aanbod','afgewezen','vervallen')),
    vacature_link  TEXT,
    brief_link     TEXT,
    cv_bestand     TEXT,
    sluitingsdatum TEXT,
    contactpersoon TEXT,
    volgende_actie TEXT,
    notities       TEXT,
    te_bevestigen  INTEGER NOT NULL DEFAULT 0,  -- 1 = status still to be confirmed by Pascal
    bron           TEXT,
    bron_sleutel   TEXT UNIQUE,
    aangemaakt     TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    bijgewerkt     TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Daily snapshots of live data points (phase 5). One row per day/project/source/key.
CREATE TABLE IF NOT EXISTS metrics (
    datum      TEXT NOT NULL,          -- ISO date
    project    TEXT NOT NULL,          -- project slug
    bron       TEXT NOT NULL,          -- e.g. 'search_console'
    sleutel    TEXT NOT NULL,          -- e.g. 'clicks'
    waarde     REAL,
    opgehaald  TEXT NOT NULL,          -- ISO datetime of fetch
    PRIMARY KEY (datum, project, bron, sleutel)
);

-- Append-only log of changes, feeds 'afgerond vs nieuw' per month and the vault export.
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY,
    tijd      TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    soort     TEXT NOT NULL,           -- 'task_created', 'task_status', 'import', ...
    object_id INTEGER,
    details   TEXT                     -- JSON
);

-- Failed logins, for rate limiting on the hosted version.
CREATE TABLE IF NOT EXISTS login_attempts (
    tijd REAL NOT NULL,                -- unix time
    ip   TEXT
);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Columns added after the first release: (table, column, definition). Added when missing.
MIGRATIONS = [
    ("tasks", "top_datum", "TEXT"),          # pinned in 'Top 3 van vandaag' on this date
    ("tasks", "wacht_tot", "TEXT"),          # hidden from Vandaag until this date
    ("projects", "volgende_taak", "INTEGER"),  # pinned next step (task id)
    ("applications", "verstuurd_op", "TEXT"),
    ("applications", "opvolgen_op", "TEXT"),   # follow-up date (nabellen/mailen)
]


def migrate(conn: sqlite3.Connection) -> None:
    for table, col, definition in MIGRATIONS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")


def setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, value))


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    migrate(conn)
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()
