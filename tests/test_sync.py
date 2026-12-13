import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from dashboard import __main__ as cli
from dashboard import config, db, importer, seed, service, vault
from tests.test_web import Client, make_app

FIXTURES = Path(__file__).parent / "fixtures" / "vault"
TODAY = dt.date(2026, 12, 13)


def fresh_db():
    conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
    db.init(conn)
    service.ensure(conn)
    seed.seed_projects(conn)
    return conn


class Parse(unittest.TestCase):
    def p(self, line):
        return service.parse_command(line, TODAY)

    def test_commands(self):
        self.assertEqual(self.p("- klaar #12"), ("taak_status", {"id": 12, "status": "klaar"}))
        self.assertEqual(self.p("- [ ] status #3 bezig"), ("taak_status", {"id": 3, "status": "bezig"}))
        self.assertEqual(self.p("deadline #4 5 jan"), ("taak_wijzig", {"id": 4, "velden": {"deadline": "2027-01-05"}}))
        self.assertEqual(self.p("eigenaar #4 claude"), ("taak_wijzig", {"id": 4, "velden": {"eigenaar": "Claude"}}))
        soort, d = self.p("nieuw klaarkit: FAQ schrijven | deadline 20 dec | eigenaar Claude | blok Site")
        self.assertEqual(soort, "taak_nieuw")
        self.assertEqual(d, {"project": "klaarkit", "titel": "FAQ schrijven", "deadline": "2026-12-20",
                             "eigenaar": "Claude", "blok": "Site"})
        self.assertEqual(self.p("project KanaalLab gepauzeerd"),
                         ("project_status", {"project": "KanaalLab", "status": "gepauzeerd"}))
        self.assertEqual(self.p("sollicitatie Garage TDI: verstuurd"),
                         ("sollicitatie_fase", {"werkgever": "Garage TDI", "fase": "verstuurd"}))
        self.assertEqual(self.p("sollicitatie Bencom Group: nabellen vrijdag")[0], "sollicitatie_actie")
        self.assertEqual(self.p("sollicitatie nieuw: Test BV | Monteur | Assen")[1],
                         {"werkgever": "Test BV", "functie": "Monteur", "plaats": "Assen"})
        soort, d = self.p("wijzig #7 | titel Nieuwe titel | deadline 2027-01-10")
        self.assertEqual(d["velden"], {"titel": "Nieuwe titel", "deadline": "2027-01-10"})
        self.assertEqual(self.p("Gewoon een opmerking")[0], "notitie")


class Apply(unittest.TestCase):
    def test_apply_and_failures(self):
        conn = fresh_db()
        conn.execute("INSERT INTO tasks (project_id, titel) VALUES (1, 'Bestaande taak')")
        conn.execute("INSERT INTO applications (werkgever) VALUES ('Garage TDI')")
        conn.commit()
        service.receive(conn, ["klaar #1", "klaar #999", "nieuw klaarkit: Iets | eigenaar Claude",
                               "nieuw onbekend: X", "project kanaallab gepauzeerd",
                               "sollicitatie garage tdi: gesprek", "notitie"], "vault", TODAY)
        for r in conn.execute("SELECT id FROM inbox").fetchall():
            service.process(conn, r["id"], True)
        res = {r["tekst"]: r["status"] for r in conn.execute("SELECT tekst, status FROM inbox")}
        self.assertEqual(res["klaar #1"], "doorgevoerd")
        self.assertEqual(res["klaar #999"], "mislukt")
        self.assertEqual(res["nieuw onbekend: X"], "mislukt")
        self.assertEqual(conn.execute("SELECT status FROM tasks WHERE id=1").fetchone()[0], "klaar")
        new = conn.execute("SELECT eigenaar, bron FROM tasks WHERE titel='Iets'").fetchone()
        self.assertEqual((new["eigenaar"], new["bron"]), ("Claude", "inbox"))
        self.assertEqual(conn.execute("SELECT status FROM projects WHERE slug='kanaallab'").fetchone()[0], "gepauzeerd")
        self.assertEqual(conn.execute("SELECT fase FROM applications").fetchone()[0], "gesprek")

    def test_reject_changes_nothing(self):
        conn = fresh_db()
        conn.execute("INSERT INTO tasks (project_id, titel) VALUES (1, 'T')")
        service.receive(conn, ["klaar #1"], "vault", TODAY)
        service.process(conn, 1, False)
        self.assertEqual(conn.execute("SELECT status FROM tasks").fetchone()[0], "open")
        self.assertEqual(conn.execute("SELECT status FROM inbox").fetchone()[0], "afgewezen")


class VaultFiles(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_inbox_roundtrip(self):
        path = vault.ensure_inbox(self.dir, TODAY)
        text = path.read_text()
        self.assertIn("title: Dashboard — Inbox", text)
        self.assertEqual(vault.read_inbox(path), [])  # help table and examples are not commands
        path.write_text(text + "- klaar #1\n- [ ] nieuw ownstack: X\n\n<!-- auto-links -->\n- [[Iets]]\n<!-- /auto-links -->\n")
        items = vault.read_inbox(path)
        self.assertEqual([t for _, t in items], ["klaar #1", "nieuw ownstack: X"])
        # Claude adds a line while we sync: it must survive
        cur = path.read_text().replace("- klaar #1\n", "- klaar #1\n- klaar #2\n")
        path.write_text(cur)
        items_shifted = [(i, t) for i, t in items]  # stale line numbers
        vault.remove_lines(path, items_shifted, TODAY)
        left = [t for _, t in vault.read_inbox(path)]
        self.assertIn("klaar #2", left)
        self.assertIn("<!-- auto-links -->\n- [[Iets]]\n<!-- /auto-links -->", path.read_text())

    def test_status_keeps_autolinks_and_created(self):
        conn = fresh_db()
        exp = service.export(conn, TODAY)
        vault.write_export(self.dir, exp, TODAY)
        status = self.dir / vault.STATUS_NOTE
        status.write_text(status.read_text().replace("aangemaakt: 2026-12-13", "aangemaakt: 2026-12-01")
                          + "\n<!-- auto-links -->\n- [[Ownstack]]\n<!-- /auto-links -->\n")
        vault.write_export(self.dir, exp, TODAY + dt.timedelta(days=1))
        text = status.read_text()
        self.assertIn("aangemaakt: 2026-12-01", text)
        self.assertIn("bijgewerkt: 2026-12-14", text)
        self.assertEqual(text.count("<!-- auto-links -->"), 1)
        data = json.loads((self.dir / vault.TASKS_JSON).read_text())
        self.assertIn("taken", data)


class EndToEnd(unittest.TestCase):
    def test_local_sync_touches_only_dashboard_folder(self):
        tmp = Path(tempfile.mkdtemp())
        v = tmp / "vault"
        shutil.copytree(FIXTURES, v)
        before = {p.relative_to(v): p.read_bytes() for p in v.rglob("*") if p.is_file()}
        cfg = config.load(vault_override=str(v))
        cfg.database = tmp / "d.db"
        plan = importer.build_plan(cfg, TODAY)
        self.assertEqual(cli.run_sync(cfg, plan, TODAY, force_local=True), 0)
        folder = v / cfg.dashboard_map
        inbox = folder / vault.INBOX_NOTE
        inbox.write_text(inbox.read_text() + "- klaar #1\n- nieuw edel-dsign: Offerte maken\n")
        self.assertEqual(cli.run_sync(cfg, importer.build_plan(cfg, TODAY), TODAY, force_local=True), 0)
        self.assertEqual(vault.read_inbox(inbox), [])
        after = {p.relative_to(v): p.read_bytes() for p in v.rglob("*") if p.is_file()}
        changed = {p for p in after if before.get(p) != after[p]}
        self.assertTrue(changed)
        self.assertTrue(all(Path(cfg.dashboard_map) in p.parents for p in changed), changed)
        status = (folder / vault.STATUS_NOTE).read_text()
        self.assertIn("Wacht op akkoord: klaar #1", status)
        conn = db.connect(cfg.database)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM inbox WHERE status='open'").fetchone()[0], 2)


class Screens(unittest.TestCase):
    def test_overview_inbox_picker(self):
        app = make_app(require_login=False)
        c = Client(app)
        for path in ("/overzicht", "/inbox", "/project/sollicitaties"):
            status, _, text = c.req("GET", path)
            self.assertTrue(status.startswith("200"), path)
        self.assertIn("Project kiezen", text)
        status, headers, _ = c.req("GET", "/project?p=klaarkit")
        self.assertEqual(headers["Location"], "/project/klaarkit")
        tok = c.csrf("/inbox")
        c.req("POST", "/inbox/nieuw", {"csrf": tok, "regels": "project dex archief\nopmerking"})
        page = c.req("GET", "/inbox")[2]
        self.assertIn("Project Dex → archief", page)
        self.assertIn("<b class=badge>2</b>", page)
        c.req("POST", "/inbox/alles", {"csrf": tok})
        conn = app.conn()
        self.assertEqual(conn.execute("SELECT status FROM projects WHERE slug='dex'").fetchone()[0], "archief")

    def test_api_sync_returns_export(self):
        app = make_app(api_key="k")
        c = Client(app)
        payload = {"tasks": [], "applications": [], "inbox": ["klaar #1"]}
        status, _, text = c.req("POST", "/api/sync", raw=json.dumps(payload).encode(),
                                headers={"HTTP_AUTHORIZATION": "Bearer k"})
        data = json.loads(text)
        self.assertEqual(data["inbox_ontvangen"], 1)
        self.assertIn("# Dashboard — Status", data["export"]["status_md"])


if __name__ == "__main__":
    unittest.main()
