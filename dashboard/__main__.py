"""Command line.

  py -m dashboard voorbeeld [--open]      proefdraai van de import (niets opslaan)
  py -m dashboard importeer [--open]      import opslaan in de lokale database
  py -m dashboard server [--host H]       dashboard lokaal starten (http://127.0.0.1:8765)
  py -m dashboard sync [--lokaal]         vault <-> dashboard: import, inbox ophalen, status en tasks.json schrijven
  py -m dashboard wachtwoord              wachtwoord-hash maken voor de hosting
  py -m dashboard demo [--uit MAP]        klikbare HTML-demo met voorbeelddata
"""
from __future__ import annotations

import argparse
import datetime as dt
import getpass
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from . import config as config_mod
from . import db, importer, report, seed, service, vault
from .config import ROOT


def load_env(path: Path = ROOT / ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines; existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def vault_activity(cfg) -> dict:
    """Last modification date per project, from its folder in the vault."""
    out = {}
    for p in seed.PROJECTS:
        folder = p.get("vault_map")
        if not folder or not (cfg.vault / folder).is_dir():
            continue
        latest = max((f.stat().st_mtime for f in (cfg.vault / folder).rglob("*.md")), default=None)
        if latest:
            out[p["slug"]] = dt.date.fromtimestamp(latest).isoformat()
    return out


def run_sync(cfg, plan, today: dt.date, force_local: bool = False) -> int:
    """Vault -> dashboard (import + inbox lines) and dashboard -> vault (status note + tasks.json)."""
    if not cfg.vault.is_dir():
        print(f"Vault niet gevonden: {cfg.vault}")
        return 1
    folder = cfg.vault / cfg.dashboard_map
    inbox_path = vault.ensure_inbox(folder, today)
    items = vault.read_inbox(inbox_path)
    payload = {"tasks": plan.tasks, "applications": plan.applications,
               "activiteit": vault_activity(cfg), "inbox": [t for _, t in items]}
    url, key = os.environ.get("DASHBOARD_URL"), os.environ.get("DASHBOARD_API_KEY")
    if url and not force_local:
        if not key:
            print("DASHBOARD_API_KEY ontbreekt in .env.")
            return 1
        req = urllib.request.Request(url.rstrip("/") + "/api/sync", method="POST",
                                     data=json.dumps(payload).encode("utf-8"),
                                     headers={"Authorization": f"Bearer {key}",
                                              "Content-Type": "application/json",
                                              "User-Agent": "dashboard-sync"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                result = json.loads(r.read())
        except urllib.error.HTTPError as err:
            print(f"Server weigerde: {err.code} {err.read()[:200]!r}")
            return 1
        except urllib.error.URLError as err:
            print(f"Server niet bereikbaar: {err.reason}")
            return 1
        where = url
    else:
        conn = db.connect(cfg.database)
        db.init(conn)
        seed.seed_projects(conn)
        result = service.sync(conn, payload, today)
        conn.close()
        where = str(cfg.database)
    # Only now that the dashboard has them: take the lines out of the inbox note.
    vault.remove_lines(inbox_path, items, today)
    written = vault.write_export(folder, result["export"], today)
    print(f"Sync met {where}: {result['nieuwe_taken']} nieuwe taken, {result['nieuwe_sollicitaties']} nieuwe "
          f"sollicitaties, {result['inbox_ontvangen']} inboxregels opgehaald.")
    pending = len(result["export"]["json"]["inbox_open"])
    if pending:
        print(f"{pending} voorstel(len) wachten op akkoord in het scherm Inbox.")
    for path in written:
        print(f"Geschreven: {path.relative_to(cfg.vault)}")
    for w in plan.warnings:
        print(f"  ! {w}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dashboard", description="Projectdashboard")
    ap.add_argument("opdracht", choices=["voorbeeld", "importeer", "server", "sync", "wachtwoord", "demo"])
    ap.add_argument("--vault", help="pad naar de vault (anders uit config.toml)")
    ap.add_argument("--config", help="pad naar config.toml")
    ap.add_argument("--open", action="store_true", help="open het resultaat in de browser")
    ap.add_argument("--host", default="127.0.0.1", help="server: adres (0.0.0.0 = bereikbaar op je wifi)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--uit", default="data/demo", help="demo: uitvoermap")
    ap.add_argument("--lokaal", action="store_true", help="sync: lokale database gebruiken, ook als DASHBOARD_URL is ingesteld")
    args = ap.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    load_env()

    if args.opdracht == "wachtwoord":
        from .web import hash_password
        pw = getpass.getpass("Nieuw wachtwoord: ")
        if len(pw) < 12:
            print("Kies minstens 12 tekens.")
            return 1
        if pw != getpass.getpass("Nogmaals: "):
            print("Komt niet overeen.")
            return 1
        print("\nZet deze waarden als omgevingsvariabelen op de hosting (Setup Python App):\n")
        print(f"DASHBOARD_PASSWORD_HASH={hash_password(pw)}")
        print(f"DASHBOARD_SECRET={secrets.token_hex(32)}")
        print(f"DASHBOARD_API_KEY={secrets.token_urlsafe(32)}")
        print("\nZet DASHBOARD_API_KEY en DASHBOARD_URL ook in .env op je laptop (voor sync).")
        return 0

    if args.opdracht == "demo":
        from . import demo
        out = Path(args.uit) if Path(args.uit).is_absolute() else ROOT / args.uit
        files = demo.build(out)
        print(f"Demo geschreven: {len(files)} bestanden in {out}")
        if args.open:
            webbrowser.open((out / "index.html").resolve().as_uri())
        return 0

    cfg = config_mod.load(Path(args.config) if args.config else None, args.vault)

    if args.opdracht == "server":
        from wsgiref.simple_server import make_server
        from .web import App
        local = args.host in ("127.0.0.1", "localhost", "::1")
        pw_hash = os.environ.get("DASHBOARD_PASSWORD_HASH")
        if not local and not pw_hash:
            print("Buiten localhost is een wachtwoord verplicht: draai eerst  py -m dashboard wachtwoord  "
                  "en zet DASHBOARD_PASSWORD_HASH en DASHBOARD_SECRET in .env")
            return 1
        app = App(cfg.database, secret=os.environ.get("DASHBOARD_SECRET"), password_hash=pw_hash,
                  api_key=os.environ.get("DASHBOARD_API_KEY"), require_login=not local,
                  vault_name=cfg.vault.name)
        url = f"http://{'127.0.0.1' if local else args.host}:{args.port}/"
        print(f"Dashboard draait op {url}  (stoppen: Ctrl+C)")
        if args.open:
            webbrowser.open(url)
        with make_server(args.host, args.port, app) as httpd:
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                pass
        return 0

    today = dt.date.today()
    plan = importer.build_plan(cfg, today)

    if args.opdracht == "sync":
        return run_sync(cfg, plan, today, force_local=args.lokaal)

    rep = report.checkbox_report(cfg)
    applied = None
    if args.opdracht == "importeer":
        if not cfg.vault.is_dir():
            print(f"Vault niet gevonden: {cfg.vault}")
            return 1
        conn = db.connect(cfg.database)
        db.init(conn)
        seed.seed_projects(conn)
        applied = importer.apply(conn, plan)
        act = vault_activity(cfg)
        for slug, day in act.items():
            conn.execute("UPDATE projects SET laatste_activiteit=? WHERE slug=? AND "
                         "(laatste_activiteit IS NULL OR laatste_activiteit<?)", (day, slug, day))
        conn.commit()
        conn.close()

    cfg.output.mkdir(parents=True, exist_ok=True)
    preview = cfg.output / "importvoorbeeld.html"
    preview.write_text(report.render_preview(cfg, plan, rep, applied=applied, today=today), encoding="utf-8")
    report.write_report_markdown(rep, cfg.output / "checkbox-rapport.md")

    print(f"Taken: {len(plan.tasks)} open · Sollicitaties: {len(plan.applications)} · "
          f"Open checkboxes in vault: {rep['open']}")
    for w in plan.warnings:
        print(f"  ! {w}")
    if applied:
        print(f"Opgeslagen in {cfg.database}: {applied}")
    print(f"Voorbeeld: {preview}")
    if args.open:
        webbrowser.open(preview.resolve().as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
