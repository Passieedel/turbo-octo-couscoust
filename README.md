# Projectdashboard

Eén dashboard voor alle projecten, taken, sollicitaties en (later) live cijfers.
Python en SQLite zonder externe packages: lokaal op de laptop of online op de eigen hosting, ook op mobiel.

## Stand

- **Fase 2 — datamodel en import**: klaar.
- **Fase 3 — schermen**: Vandaag, Overzicht (totalen, maandgrafiek, alle projecten), Project-detail (via de projectkiezer bovenaan), Taken, Sollicitaties (kanban) en Inbox. Mobiel eerst, werkt zonder JavaScript, met login voor de online versie. Zie `docs/HOSTING.md`.
- **Fase 4 — vault-koppeling voor Claude in de chat**: statusnotitie, `tasks.json` en een inbox in `06 Systemen/Dashboard`.

## Fase 2 — datamodel en import

- `dashboard/db.py` — SQLite-schema: `projects`, `tasks`, `applications`, `metrics` (dagcijfers, fase 5), `events` (log).
- `dashboard/seed.py` — alle projecten uit de handoff met voorgestelde status, plus de 11 sollicitaties uit de artifacts.
- `dashboard/importer.py` — leest de takennotities en de sollicitatietabel uit de vault. **Schrijft nooit naar de vault.**
- `dashboard/report.py` — telt alle checkboxes in de vault per map en per notitie, en maakt het importvoorbeeld.
- `config.toml` — vaultpad en takenbronnen. Afwijkingen per machine in `config.local.toml` (niet in Git).

## Gebruik (Windows, PowerShell)

Python 3.11 of nieuwer. In de map van deze repo:

```bash
py -m dashboard voorbeeld --open
```

Proefdraai: leest de vault en opent `data\importvoorbeeld.html`. Er wordt niets opgeslagen.

```bash
py -m dashboard importeer --open
```

Slaat projecten, taken en sollicitaties op in `data\dashboard.db`. Je kunt dit veilig opnieuw draaien:
bestaande taken worden niet dubbel toegevoegd en niet overschreven. Na de eerste import is het dashboard de bron.

Ook geschreven: `data\checkbox-rapport.md`, het rapport van alle open checkboxes per map.
Notities in `02 Werk - First Brands` tellen alleen mee in het totaal.

## Wat de import doet

- Alleen open taken (`- [ ]`, `- [/]` → bezig, `- [>]` → wacht). Afgevinkte (`[x]`) en geschrapte (`[-]`) taken tellen wel mee in de controle.
- Blok = de koppen boven de taak (`## Blok 1 › ### Techniek`).
- Deadline = de eerste datum in de tekst (`26 nov`, `5 jan`, `17 december 2026`, `2026-12-20`). Een datum zonder jaar valt tussen 3 maanden terug en 9 maanden vooruit.
- Ingesprongen bullets onder een taak komen in de beschrijving; geneste checkboxes worden subtaken.
- Frontmatter, codeblokken en het `<!-- auto-links -->`-blok worden overgeslagen.
- Sollicitaties: de eerste tabel met een kolom *Vacature* of *Werkgever*. Fase en spoor worden geraden uit de tekst; de oorspronkelijke rij staat in de notities.

## Dashboard lokaal

```bash
py -m dashboard importeer
```

```bash
py -m dashboard server --open
```

Opent http://127.0.0.1:8765. Op localhost is er geen login nodig.

Klikbare demo met voorbeelddata (wordt geschreven naar `data\demo`):

```bash
py -m dashboard demo --open
```

## Online (hosting) en sync

Zie `docs/HOSTING.md`. Kort gezegd: de online versie is de bron van waarheid en `py -m dashboard sync`
stuurt vanaf de laptop nieuwe taken en sollicitaties uit de vault erheen.

## Claude in de chat (fase 4)

`py -m dashboard sync` doet in één keer:

1. nieuwe taken en sollicitaties uit de vault naar het dashboard (bestaande worden niet overschreven);
2. de regels onder **Wijzigingen** in `06 Systemen/Dashboard/Dashboard — Inbox.md` naar het scherm Inbox,
   en die regels daarna uit de notitie weghalen;
3. `Dashboard — Status.md` en `tasks.json` in dezelfde map opnieuw schrijven.

Zonder `DASHBOARD_URL` in `.env` (of met `--lokaal`) gebruikt sync de lokale database.

Claude in de chat leest de statusnotitie of `tasks.json` en schrijft voorstellen in de inbox, bijvoorbeeld
`klaar #12` of `nieuw klaarkit: FAQ schrijven | deadline 20 dec | eigenaar Claude`. De volledige lijst staat
bovenin de inboxnotitie. Niets verandert zonder jouw klik in het scherm Inbox.

Het dashboard schrijft alleen in `06 Systemen/Dashboard`. Een `<!-- auto-links -->`-blok in die notities
blijft staan zoals het is.

### Automatisch synchroniseren (Windows Taakplanner)

Elk uur, vanuit de map van de repo (pas het pad aan):

```bash
schtasks /Create /SC HOURLY /TN "Dashboard sync" /TR "cmd /c cd /d C:\pad\naar\repo && py -m dashboard sync >> data\sync.log 2>&1"
```

## Tests

```bash
py -m unittest
```

De tests draaien op een nagemaakte vault in `tests/fixtures/vault`.
