"""Command line:  py -m dashboard voorbeeld | importeer   [--vault PAD] [--open]"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
import webbrowser

from . import config as config_mod
from . import db, importer, report, seed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dashboard", description="Projectdashboard")
    ap.add_argument("opdracht", choices=["voorbeeld", "importeer"],
                    help="voorbeeld = proefdraai zonder opslaan; importeer = opslaan in SQLite")
    ap.add_argument("--vault", help="pad naar de vault (anders uit config.toml)")
    ap.add_argument("--config", help="pad naar config.toml")
    ap.add_argument("--open", action="store_true", help="open het voorbeeld in de browser")
    args = ap.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    from pathlib import Path
    cfg = config_mod.load(Path(args.config) if args.config else None, args.vault)
    today = dt.date.today()
    plan = importer.build_plan(cfg, today)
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
        conn.close()

    cfg.output.mkdir(parents=True, exist_ok=True)
    preview = cfg.output / "importvoorbeeld.html"
    preview.write_text(report.render_preview(cfg, plan, rep, applied=applied, today=today),
                       encoding="utf-8")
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
