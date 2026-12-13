# Dashboard online zetten (DirectAdmin, zelfde hosting als Ownstack)

Het dashboard is een Python-app zonder externe packages. DirectAdmin kan die draaien via
**Setup Python App** (CloudLinux/Passenger). De database staat op de server; de laptop stuurt de vault-import erheen.

## 0. Controleren of het kan

Log in op DirectAdmin en zoek onder *Extra Features* (of *Advanced*) naar **Setup Python App**.
Staat het er niet, vraag de hoster of Python-apps (CloudLinux Python Selector) in je pakket zitten.
Zo niet, laat het me weten: dan kies ik een andere route.

## 1. Subdomein en HTTPS

1. Maak in DirectAdmin een subdomein aan, bijvoorbeeld `dashboard.jouwdomein.nl`.
2. Zet SSL (Let's Encrypt) aan voor dat subdomein en forceer HTTPS.

## 2. Geheimen maken (op de laptop)

```bash
py -m dashboard wachtwoord
```

Je krijgt drie regels: `DASHBOARD_PASSWORD_HASH`, `DASHBOARD_SECRET` en `DASHBOARD_API_KEY`.
Deze gaan nooit in Git of in de vault.

## 3. App aanmaken

In **Setup Python App** → *Create application*:

| Veld | Waarde |
|---|---|
| Python version | de hoogste die er staat (minimaal 3.9) |
| Application root | `dashboard-app` (buiten `public_html`) |
| Application URL | het subdomein uit stap 1 |
| Application startup file | `passenger_wsgi.py` |
| Application Entry point | `application` |

Omgevingsvariabelen (in hetzelfde scherm):

| Naam | Waarde |
|---|---|
| `DASHBOARD_DB` | `/home/<gebruiker>/dashboard-data/dashboard.db` (buiten `public_html`) |
| `DASHBOARD_PASSWORD_HASH` | uit stap 2 |
| `DASHBOARD_SECRET` | uit stap 2 |
| `DASHBOARD_API_KEY` | uit stap 2 |
| `DASHBOARD_VAULT_NAME` | `Obsidian Vault` (voor de knoppen die een notitie in Obsidian openen) |

## 4. Code uploaden

Upload de map `dashboard/` en het bestand `passenger_wsgi.py` naar `dashboard-app`
(Bestandsbeheer, of met SSH: `git clone` van deze repo). Klik daarna op **Restart**.
Open het subdomein: je ziet het inlogscherm.

## 5. Laptop koppelen

Maak in de repomap op je laptop een bestand `.env` (staat in `.gitignore`):

```
DASHBOARD_URL=https://dashboard.jouwdomein.nl
DASHBOARD_API_KEY=<de sleutel uit stap 2>
```

Stuur daarna de vault-import naar de server:

```bash
py -m dashboard sync
```

Dit kun je veilig herhalen: bestaande taken worden niet overschreven, alleen nieuwe toegevoegd.

## Op je telefoon

Open het subdomein en log in. Kies daarna in je browser "Zet op beginscherm":
het dashboard opent dan als een app.

## Beveiliging

- Login met wachtwoord (PBKDF2), sessiecookie `HttpOnly`, `Secure` en `SameSite=Strict`, 30 dagen geldig.
- Na 5 foute pogingen in 15 minuten blokkeert de login voor dat IP-adres.
- Alle formulieren hebben een CSRF-token. Strenge Content-Security-Policy. Zoekmachines worden geweerd (`noindex`, `robots.txt`).
- De sync-koppeling (`/api/import`) werkt alleen met de API-sleutel.
