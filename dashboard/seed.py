"""Initial projects and applications (handoff §4 and §6).

Seeding only inserts rows that do not exist yet: once a project is in the
database, Pascal's own edits (status, milestone, ...) win.
"""
from __future__ import annotations

import json
import sqlite3

PROJECTS = [
    # --- In het PMS -------------------------------------------------------
    dict(slug="ownstack", naam="Ownstack", status="focus", in_pms=1, volgorde=10,
         wat="ownstack.nl: NL-contentsite over thuisservers/self-hosting (WordPress via "
             "DirectAdmin), tools-platform, Homelab Simulator, Engelse versie (Polylang), "
             "socials (Instagram @ownstack_nl, Bluesky @ownstack.bsky.social, Pinterest, Facebook).",
         mijlpaal="AdSense-heraanvraag begin januari 2027", mijlpaal_datum="2027-01-05",
         vault_map="03 Boreas Lumen/Ownstack",
         links={"site": "https://ownstack.nl", "bluesky": "https://bsky.app/profile/ownstack.bsky.social",
                "instagram": "https://instagram.com/ownstack_nl"}),
    dict(slug="klaarkit", naam="Klaarkit", status="focus", in_pms=1, volgorde=20,
         wat="Marketingkits voor zzp'ers (NL).",
         mijlpaal="Verkoop open op 5 januari 2027 (platformkeuze Payhip of WooCommerce+Mollie staat open)",
         mijlpaal_datum="2027-01-05", vault_map="03 Boreas Lumen/Klaarkit"),
    dict(slug="edel-dsign", naam="Edel-Dsign", status="focus", in_pms=1, volgorde=30,
         wat="Website voor het bedrijf van Pascals zus (belettering, borden, kleding).",
         mijlpaal="Intake gedaan; materialen ophalen"),
    dict(slug="boreas-lumen", naam="Boreas Lumen", status="actief", in_pms=1, volgorde=40,
         wat="Paraplunaam/eenmanszaak, boreas-lumen.nl, KvK-inschrijving.",
         mijlpaal="KvK-registratie, rol bepalen (alleen eigen labels of ook klantwerk)",
         vault_map="03 Boreas Lumen/_Onderneming", links={"site": "https://boreas-lumen.nl"}),
    dict(slug="talecartridge", naam="Talecartridge", status="actief", in_pms=1, volgorde=50,
         wat="Internationale AI-solo-RPG-cartridges (talecartridge.com), Patreon-freemium, itch.io. "
             "Map in de vault heet nog Lorecart.",
         mijlpaal="Mirewick op itch.io 17 dec 2026 (The Lantern Ferry gratis sinds 3 dec)",
         mijlpaal_datum="2026-12-17", vault_map="03 Boreas Lumen/Lorecart",
         links={"site": "https://talecartridge.com"}),
    dict(slug="youtube", naam="YouTube", status="actief", in_pms=1, volgorde=60,
         wat="Drie kanalen: Ownstack, Mark's Tech Adventure (memekanaal), The Lorekeeper "
             "(fantasy-lore, HP-animaties). Ownstack-kanaal en Mark's Tech Adventure hebben "
             "nog geen takennotitie.",
         vault_map="03 Boreas Lumen/YouTube"),
    # --- Buiten het PMS ---------------------------------------------------
    dict(slug="sollicitaties", naam="Sollicitaties / loopbaan", status="focus", volgorde=5,
         wat="Sollicitatiepijplijn; zie het scherm Sollicitaties.",
         laatste_activiteit="2026-12-12", vault_map="01 Kompas/Loopbaan"),
    dict(slug="idle-slots", naam="Idle Slots", status="actief", volgorde=110,
         wat="Game (Google Play), analyse naast Idle Dice 2, playtest.",
         laatste_activiteit="2026-12-12"),
    dict(slug="kanaallab", naam="KanaalLab", status="actief", volgorde=120,
         wat="NL faceless YouTube-kanaal over YouTube-groei, video's via Claude Code.",
         laatste_activiteit="2026-11-29"),
    dict(slug="hp-lore-animaties", naam="HP-lore-animaties", status="actief", volgorde=61,
         ouder_slug="youtube",
         wat="Engelse animatievideo's (Goblin Rebellions, Wendelin the Weird, Why Wizards "
             "Started Hiding); onderdeel van The Lorekeeper.",
         laatste_activiteit="2026-11-22"),
    dict(slug="hiddenknowledge", naam="hiddenknowledge.org", status="actief", volgorde=130,
         wat="Guerrillamarketingplan \"Operation Switch-Off\" (stond sinds de zomer stil).",
         laatste_activiteit="2026-12-05", links={"site": "https://hiddenknowledge.org"}),
    dict(slug="food-club-calculator", naam="Food Club-calculator", status="idee", volgorde=200,
         wat="HTML-tool. (Nog navragen wat het precies is.)", laatste_activiteit="2026-12-09"),
    dict(slug="edelsteentjes", naam="De Edelsteentjes", status="idee", volgorde=210,
         wat="Web-app over edelstenen met 3D-modellen; merkpakket gemaakt.",
         laatste_activiteit="2026-11-06"),
    dict(slug="huisdierengame", naam="Virtuele-huisdierengame", status="idee", volgorde=220,
         wat="Privé virtuele-huisdierengame (Neopets/Pokémon-achtig).",
         laatste_activiteit="2026-11-01"),
    dict(slug="publishing-portfolio", naam="Publishing-portfolio", status="gepauzeerd", volgorde=300,
         wat="slimgeldbewust.nl, zuinigmaarzalig.nl, bijverdiengids.nl, eersteaandeel.nl, "
             "nederlandsgeschiedenis.nl, Horological Archive.",
         laatste_activiteit="2026-08-31"),
    dict(slug="dex", naam="Dex", status="gepauzeerd", volgorde=310,
         wat="Ouder project.", laatste_activiteit="2026-08-31"),
    dict(slug="astaplays", naam="AstaPlays", status="gepauzeerd", volgorde=320,
         wat="Ouder project. (Archief?)", laatste_activiteit="2026-08-31"),
    dict(slug="stockfotografie", naam="Stockfotografie", status="gepauzeerd", volgorde=330,
         wat="Ouder project.", laatste_activiteit="2026-08-31"),
]

# Applications mentioned in artifacts (12 dec) but not in the vault table.
# Whether they were sent is unknown: te_bevestigen = 1.
EXTRA_APPLICATIONS = [
    dict(werkgever="Garage TDI"),
    dict(werkgever="Chocoladebezorgd", functie="CRM & marketing automation"),
    dict(werkgever="Belisol Assen", functie="Commercieel binnendienst", plaats="Assen"),
    dict(werkgever="Kaasmakerij Oosterwolde", plaats="Oosterwolde"),
    dict(werkgever="Jari Techniek"),
    dict(werkgever="Nehlsen Metaal Recycling"),
    dict(werkgever="FlexiblePlus", functie="Leerling-telecommonteur"),
    dict(werkgever="Vebu Hoogeveen", plaats="Hoogeveen"),
    dict(werkgever="Kringloop RataPlan", functie="Bedrijfsleider"),
    dict(werkgever="Bencom Group", functie="Online marketeer"),
    dict(werkgever="Decom People", functie="Technisch medewerker preventief onderhoud"),
]


def seed_projects(conn: sqlite3.Connection) -> int:
    added = 0
    for p in PROJECTS:
        row = dict(p)
        row["links"] = json.dumps(row.get("links") or {}, ensure_ascii=False)
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        cur = conn.execute(
            f"INSERT OR IGNORE INTO projects ({cols}) VALUES ({marks})", tuple(row.values())
        )
        added += cur.rowcount
    conn.commit()
    return added
