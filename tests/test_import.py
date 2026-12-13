import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path

from dashboard import config, db, importer, markdown as md, report, seed

FIXTURES = Path(__file__).parent / "fixtures" / "vault"
TODAY = dt.date(2026, 12, 13)


def cfg():
    c = config.load(vault_override=str(FIXTURES))
    c.database = Path(tempfile.mkdtemp()) / "t.db"
    return c


class Dates(unittest.TestCase):
    def test_year_inference(self):
        self.assertEqual(md.find_date("voor 26 nov", TODAY), dt.date(2026, 11, 26))
        self.assertEqual(md.find_date("op 5 jan", TODAY), dt.date(2027, 1, 5))
        self.assertEqual(md.find_date("17 december 2026", TODAY), dt.date(2026, 12, 17))
        self.assertEqual(md.find_date("deadline 2027-02-01", TODAY), dt.date(2027, 2, 1))
        self.assertIsNone(md.find_date("Blok 1 van 7", TODAY))
        self.assertIsNone(md.find_date("31 feb", TODAY))


class Tasks(unittest.TestCase):
    def setUp(self):
        self.plan = importer.build_plan(cfg(), TODAY)
        self.by_title = {t["titel"]: t for t in self.plan.tasks}

    def test_only_open_tasks_outside_code_and_autolinks(self):
        own = [t for t in self.plan.tasks if t["project"] == "ownstack"]
        self.assertEqual(len(own), 5)
        titles = " ".join(t["titel"] for t in own)
        for absent in ("Cookiebanner", "code", "auto-links", "Oude vergelijking"):
            self.assertNotIn(absent, titles)

    def test_block_status_deadline(self):
        t = self.by_title["Privacyverklaring bijwerken voor 26 nov"]
        self.assertEqual(t["blok"], "Blok 1 — AdSense › Techniek")
        self.assertEqual(t["deadline"], "2026-11-26")
        self.assertEqual(self.by_title["Core Web Vitals verbeteren"]["status"], "bezig")
        self.assertEqual(self.by_title["AdSense-heraanvraag indienen 5 jan"]["deadline"], "2027-01-05")
        self.assertEqual(self.by_title["Artikel over Proxmox schrijven (deadline 2026-12-20)"]["deadline"],
                         "2026-12-20")

    def test_subtask_and_details(self):
        parent = self.by_title["AdSense-heraanvraag indienen 5 jan"]
        self.assertIn("ads.txt klopt", parent["beschrijving"])
        child = self.by_title["ads.txt controleren"]
        self.assertIn("Subtaak van: AdSense", child["beschrijving"])

    def test_section_filter(self):
        edel = [t["titel"] for t in self.plan.tasks if t["project"] == "edel-dsign"]
        self.assertEqual(edel, ["Logo's ophalen bij zus 12 dec", "Foto's van belettering verzamelen"])

    def test_missing_notes_warn(self):
        self.assertTrue(any("Klaarkit" in w for w in self.plan.warnings))
        self.assertFalse(any("interview" in w for w in self.plan.warnings))  # optioneel


class Applications(unittest.TestCase):
    def setUp(self):
        self.apps = {a["werkgever"]: a for a in importer.build_plan(cfg(), TODAY).applications}

    def test_table_rows(self):
        a = self.apps["Voorbeeld BV"]
        self.assertEqual((a["functie"], a["plaats"], a["fase"], a["spoor"]),
                         ("Online marketeer", "Assen", "verstuurd", "marketing/SEA"))
        self.assertEqual(a["vacature_link"], "https://example.com/v1")
        self.assertEqual(a["brief_link"], "[[Brief Voorbeeld BV]]")
        b = self.apps["Techniek Noord"]
        self.assertEqual((b["functie"], b["plaats"], b["fase"], b["spoor"]),
                         ("Monteur onderhoud", "Hoogeveen", "te_doen", "techniek/handwerk"))
        self.assertEqual(b["sluitingsdatum"], "2026-12-20")

    def test_extras_dedup_against_table(self):
        self.assertEqual(self.apps["Bencom Group"]["fase"], "gesprek")
        self.assertEqual(self.apps["Bencom Group"]["te_bevestigen"], 0)
        self.assertEqual(self.apps["Garage TDI"]["te_bevestigen"], 1)
        self.assertEqual(self.apps["FlexiblePlus"]["spoor"], "techniek/handwerk")
        self.assertEqual(len(self.apps), 3 + len(seed.EXTRA_APPLICATIONS) - 1)


class Database(unittest.TestCase):
    def test_import_is_idempotent(self):
        c = cfg()
        conn = db.connect(c.database)
        db.init(conn)
        seed.seed_projects(conn)
        plan = importer.build_plan(c, TODAY)
        first = importer.apply(conn, plan)
        self.assertEqual(first["nieuwe_taken"], len(plan.tasks))
        conn.execute("UPDATE tasks SET status='klaar' WHERE titel LIKE 'Privacy%'")
        second = importer.apply(conn, importer.build_plan(c, TODAY))
        self.assertEqual(second, {"nieuwe_taken": 0, "nieuwe_sollicitaties": 0})
        status = conn.execute("SELECT status FROM tasks WHERE titel LIKE 'Privacy%'").fetchone()[0]
        self.assertEqual(status, "klaar")  # dashboard wins after first import
        self.assertEqual(seed.seed_projects(conn), 0)

    def test_vault_untouched(self):
        before = {p: p.stat().st_mtime_ns for p in FIXTURES.rglob("*") if p.is_file()}
        c = cfg()
        conn = db.connect(c.database)
        db.init(conn)
        seed.seed_projects(conn)
        importer.apply(conn, importer.build_plan(c, TODAY))
        after = {p: p.stat().st_mtime_ns for p in FIXTURES.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


class Report(unittest.TestCase):
    def test_counts_and_privacy(self):
        c = cfg()
        rep = report.checkbox_report(c)
        self.assertNotIn(".obsidian", rep["folders"])
        fb = rep["folders"]["02 Werk - First Brands"]
        self.assertTrue(fb["alleen_totaal"])
        html = report.render_preview(c, importer.build_plan(c, TODAY), rep, applied=None, today=TODAY)
        self.assertNotIn("Klant A", html)
        self.assertIn("deels takenbron", html)


if __name__ == "__main__":
    unittest.main()
