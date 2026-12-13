"""Top 3, next step, focus signals, follow-ups, quick add, search, undo, snooze, week, Claude section."""
import datetime as dt
import json
import unittest

from dashboard import db, service
from tests.test_web import Client, make_app

TODAY = dt.date.today()  # set_phase uses the real date for follow-ups
T = TODAY.isoformat()


class Base(unittest.TestCase):
    def setUp(self):
        self.app = make_app(require_login=False)
        self.app._today = TODAY
        self.c = Client(self.app)
        self.db = self.app.conn()
        pid = {r["slug"]: r["id"] for r in self.db.execute("SELECT id, slug FROM projects")}
        self.pid = pid
        for titel, proj, extra in (("Eerste", "ownstack", {}), ("Tweede", "ownstack", {"status": "bezig"}),
                                   ("Derde", "klaarkit", {"deadline": T}), ("Vierde", "klaarkit", {}),
                                   ("Voor Claude", "klaarkit", {"eigenaar": "Claude", "beschrijving": "- context"})):
            row = {"project_id": pid[proj], "titel": titel, **extra}
            self.db.execute(f"INSERT INTO tasks ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                            tuple(row.values()))
        self.db.commit()
        self.tok = self.c.csrf("/")

    def tid(self, titel):
        return self.db.execute("SELECT id FROM tasks WHERE titel=?", (titel,)).fetchone()[0]

    def post(self, path, **data):
        return self.c.req("POST", path, {"csrf": self.tok, **data})


class Top3(Base):
    def test_pin_max_three_and_unpin(self):
        for name in ("Eerste", "Tweede", "Derde"):
            self.post(f"/taak/{self.tid(name)}/top", terug="/")
        _, headers, _ = self.post(f"/taak/{self.tid('Vierde')}/top", terug="/")
        self.assertEqual(headers["Location"], "/?top=vol")
        page = self.c.req("GET", "/")[2]
        self.assertIn("3/3", page)
        self.post(f"/taak/{self.tid('Eerste')}/top", terug="/")
        self.assertIsNone(self.db.execute("SELECT top_datum FROM tasks WHERE titel='Eerste'").fetchone()[0])

    def test_yesterday_suggested(self):
        y = (TODAY - dt.timedelta(days=1)).isoformat()
        self.db.execute("UPDATE tasks SET top_datum=? WHERE titel='Vierde'", (y,))
        self.db.commit()
        self.assertIn("gisteren niet af", self.c.req("GET", "/")[2])


class NextStepAndSignals(Base):
    def test_next_step_auto_and_pinned(self):
        p = self.db.execute("SELECT * FROM projects WHERE slug='ownstack'").fetchone()
        step, pinned = service.next_step(self.db, p)
        self.assertEqual((step["titel"], pinned), ("Tweede", False))  # bezig first
        tid = self.tid("Eerste")
        self.post(f"/taak/{tid}", titel="Eerste", status="open", eigenaar="Pascal", project="ownstack",
                  volgende="1", terug="/")
        p = self.db.execute("SELECT * FROM projects WHERE slug='ownstack'").fetchone()
        step, pinned = service.next_step(self.db, p)
        self.assertEqual((step["titel"], pinned), ("Eerste", True))
        self.assertIn("Volgende stap", self.c.req("GET", "/projecten")[2])

    def test_focus_signals(self):
        sig = service.focus_signals(self.db, TODAY)
        self.assertTrue(sig["te_veel"])  # 4 focus projects in the seed, max 3
        self.assertIn("KanaalLab", [q["naam"] for q in sig["stil"]])  # last activity 29 nov 2026 or none
        self.post("/project/kanaallab/stil-negeren", terug="/")
        self.assertNotIn("KanaalLab", [q["naam"] for q in service.focus_signals(self.db, TODAY)["stil"]])
        self.assertIn("projecten in focus", self.c.req("GET", "/")[2])


class Applications(Base):
    def test_follow_up_cycle_and_funnel(self):
        self.db.execute("INSERT INTO applications (werkgever, spoor) VALUES ('Garage TDI', 'techniek/handwerk')")
        self.db.commit()
        aid = self.db.execute("SELECT id FROM applications").fetchone()[0]
        self.post(f"/sollicitatie/{aid}/fase", fase="verstuurd", terug="/sollicitaties")
        a = self.db.execute("SELECT * FROM applications").fetchone()
        self.assertEqual(a["verstuurd_op"], T)
        self.assertEqual(a["opvolgen_op"], (TODAY + dt.timedelta(days=7)).isoformat())
        self.db.execute("UPDATE applications SET opvolgen_op=?", (T,))
        self.db.commit()
        self.assertIn("Sollicitaties opvolgen", self.c.req("GET", "/")[2])
        self.post(f"/sollicitatie/{aid}/opvolgen", dagen="7")
        self.assertNotIn("Sollicitaties opvolgen", self.c.req("GET", "/")[2])
        self.post(f"/sollicitatie/{aid}/fase", fase="gesprek", terug="/sollicitaties")
        fun = {r["spoor"]: r for r in service.funnel(self.db)}
        self.assertEqual((fun["techniek/handwerk"]["verstuurd"], fun["techniek/handwerk"]["reactie"],
                          fun["techniek/handwerk"]["gesprek"]), (1, 1, 1))
        self.assertIn("Trechter per spoor", self.c.req("GET", "/sollicitaties")[2])


class Convenience(Base):
    def test_quick_add(self):
        _, headers, _ = self.post("/snel", wat="klaarkit: FAQ schrijven 20 dec @claude !", terug="/", top="1")
        t = self.db.execute("SELECT * FROM tasks WHERE titel LIKE 'FAQ%'").fetchone()
        self.assertEqual((t["eigenaar"], t["prioriteit"], t["top_datum"], t["bron"]), ("Claude", 1, T, "dashboard"))
        self.assertEqual(t["titel"], "FAQ schrijven 20 dec")
        self.assertTrue(t["deadline"].endswith("-12-20"))
        self.assertIn("toegevoegd=", headers["Location"])
        self.assertIn("Toegevoegd:", self.c.req("GET", headers["Location"])[2])
        _, headers, _ = self.post("/snel", wat="zonder project", terug="/")
        self.assertIn("fout=1", headers["Location"])
        self.post("/snel", wat="Met gekozen project", project="ownstack", terug="/")
        self.assertEqual(self.db.execute("SELECT p.slug FROM tasks t JOIN projects p ON p.id=t.project_id "
                                         "WHERE titel='Met gekozen project'").fetchone()[0], "ownstack")

    def test_search(self):
        page = self.c.req("GET", "/zoek?q=Derde")[2]
        self.assertIn("Derde", page)
        self.assertNotIn(">Eerste<", page)
        self.assertIn("Klaarkit", self.c.req("GET", "/zoek?q=klaar")[2])

    def test_undo(self):
        tid = self.tid("Eerste")
        _, headers, _ = self.post(f"/taak/{tid}/status", status="klaar", terug="/")
        page = self.c.req("GET", headers["Location"])[2]
        self.assertIn("Ongedaan", page)
        self.post(f"/taak/{tid}/status", status="open", terug="/", stil="1")
        self.assertEqual(self.db.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0], "open")

    def test_snooze_hides_from_today(self):
        tid = self.tid("Derde")
        self.post(f"/taak/{tid}", titel="Derde", status="open", eigenaar="Pascal", project="klaarkit",
                  deadline=T, wacht_snel="7", terug="/")
        self.assertNotIn(">Derde<", self.c.req("GET", "/")[2])
        self.assertIn("wacht tot", self.c.req("GET", "/project/klaarkit")[2])


class ClaudeAndWeek(Base):
    def test_inbox_auto_safe(self):
        self.post("/instelling", naam="inbox_auto_veilig", waarde="1", terug="/inbox")
        service.receive(self.db, [f"klaar #{self.tid('Eerste')}", "project dex archief"], "vault", TODAY)
        rows = {r["tekst"]: r["status"] for r in self.db.execute("SELECT tekst, status FROM inbox")}
        self.assertEqual(rows[f"klaar #{self.tid('Eerste')}"], "doorgevoerd")
        self.assertEqual(rows["project dex archief"], "open")  # never automatic
        self.post("/instelling", naam="inbox_auto_veilig", waarde="evil", terug="/inbox")
        self.assertEqual(db.setting(self.db, "inbox_auto_veilig"), "1")

    def test_wacht_command(self):
        soort, d = service.parse_command("wacht #3 20 dec", TODAY)
        self.assertEqual(soort, "taak_wacht")
        soort, d = service.parse_command("opvolgen Garage TDI: 20 dec", TODAY)
        self.assertEqual(soort, "sollicitatie_opvolgen")

    def test_export_has_claude_section_and_week(self):
        self.post(f"/taak/{self.tid('Eerste')}/status", status="klaar", terug="/")
        exp = service.export(self.db, TODAY)
        self.assertIn("## Werk voor Claude", exp["status_md"])
        self.assertIn("**Voor Claude**", exp["status_md"])
        self.assertIn("  - context", exp["status_md"])
        self.assertIn("## Signalen", exp["status_md"])
        self.assertIn("Eerste", exp["week"]["md"])
        page = self.c.req("GET", "/week")[2]
        self.assertIn("Eerste", page)
        self.assertTrue(self.c.req("GET", "/week?w=-1")[0].startswith("200"))


if __name__ == "__main__":
    unittest.main()


class WeekNote(unittest.TestCase):
    def test_week_note_written_and_kept(self):
        import tempfile
        from pathlib import Path
        from dashboard import vault
        conn = make_app(require_login=False).conn()
        exp = service.export(conn, TODAY)
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            written = vault.write_export(folder, exp, TODAY)
            name = vault.week_note_name(*exp["json"]["week"])
            self.assertIn(folder / name, written)
            note = (folder / name).read_text(encoding="utf-8")
            self.assertTrue(note.startswith("---\ntitle: " + name[:-3]))
            self.assertIn("tags: [dashboard, weekoverzicht]", note)
            (folder / name).write_text(note.replace(f"aangemaakt: {T}", "aangemaakt: 2026-01-01")
                                       + "\n<!-- auto-links -->\n- [[X]]\n<!-- /auto-links -->\n", encoding="utf-8")
            vault.write_export(folder, exp, TODAY)
            note = (folder / name).read_text(encoding="utf-8")
            self.assertIn("aangemaakt: 2026-01-01", note)
            self.assertIn("<!-- auto-links -->\n- [[X]]\n<!-- /auto-links -->", note)
            self.assertIn("[[" + name[:-3] + "]]", (folder / vault.STATUS_NOTE).read_text(encoding="utf-8"))
            self.assertEqual({p.parent for p in folder.rglob("*")}, {folder})


class Migration(unittest.TestCase):
    def test_old_database_gets_new_columns(self):
        import sqlite3, tempfile, os
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.db")
            c = sqlite3.connect(path)
            c.executescript(db.SCHEMA)
            for table, col, _ in db.MIGRATIONS:  # back to how a version-2 database looked
                if col in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                    c.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
            c.execute("INSERT INTO projects (slug, naam, status) VALUES ('x', 'X', 'actief')")
            c.execute("INSERT INTO tasks (project_id, titel) VALUES (1, 'oud')")
            c.commit()
            c.close()
            from pathlib import Path
            conn = db.connect(Path(path))
            db.init(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
            self.assertTrue({"top_datum", "wacht_tot"} <= cols)
            self.assertTrue({"verstuurd_op", "opvolgen_op"} <= {r[1] for r in conn.execute("PRAGMA table_info(applications)")})
            self.assertEqual(conn.execute("SELECT titel FROM tasks").fetchone()[0], "oud")
            db.init(conn)  # idempotent
