"""Configuration: config.toml next to the repo root, overridable per machine."""
from __future__ import annotations

try:
    import tomllib
except ImportError:  # Python < 3.11 (e.g. on the hosting); only the laptop needs config.toml
    tomllib = None
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class TaskSource:
    project: str
    notitie: str                 # vault-relative path
    sectie: str | None = None    # only checkboxes under this heading
    verwacht: int | None = None  # number mentioned in the handoff, for a sanity check
    optioneel: bool = False      # missing note / no tasks is not a warning


@dataclass
class Config:
    vault: Path
    database: Path
    output: Path
    takenbronnen: list[TaskSource] = field(default_factory=list)
    sollicitaties: str | None = None
    dashboard_map: str = "06 Systemen/Dashboard"
    rapport_uitsluiten: list[str] = field(default_factory=list)
    rapport_alleen_totaal: list[str] = field(default_factory=list)


def load(path: Path | None = None, vault_override: str | None = None) -> Config:
    path = path or ROOT / "config.toml"
    local = path.with_name("config.local.toml")
    with open(path, "rb") as f:
        data = tomllib.load(f)
    if local.exists():
        with open(local, "rb") as f:
            data.update(tomllib.load(f))

    def resolve(p: str) -> Path:
        q = Path(p)
        return q if q.is_absolute() else ROOT / q

    rapport = data.get("rapport", {})
    return Config(
        vault=Path(vault_override or data["vault"]),
        database=resolve(data.get("database", "data/dashboard.db")),
        output=resolve(data.get("output", "data")),
        takenbronnen=[TaskSource(**t) for t in data.get("takenbronnen", [])],
        sollicitaties=data.get("sollicitaties", {}).get("notitie"),
        dashboard_map=data.get("dashboard_map", "06 Systemen/Dashboard"),
        rapport_uitsluiten=rapport.get("uitsluiten", []),
        rapport_alleen_totaal=rapport.get("alleen_totaal", []),
    )
