# BFF-Demo: Svelte-SPA + Python-BFF + Python-API

Ein lauffähiges, lokales Beispiel für das **Backend-for-Frontend-Muster (BFF)** zur
Authentifizierung von Single-Page-Applications.

Die Kernidee: **Der Browser bekommt keinen einzigen Token.** Er erhält nur ein
`HttpOnly`-Session-Cookie. Login, Token-Speicherung, Token-Erneuerung und der Aufruf der API
passieren ausschließlich serverseitig im BFF. Die eigentliche API ist nur intern erreichbar
und prüft trotzdem jedes Token selbst.

Das Setup ist so geschnitten, dass es später möglichst direkt auf **Azure Container Apps (ACA)**
mit **Entra ID** übertragen werden kann. Lokal übernimmt **Keycloak** die Rolle des Identity
Providers.

---

## Inhalt

- [Warum ein BFF?](#warum-ein-bff)
- [Architektur](#architektur)
- [Schnellstart](#schnellstart)
- [Was man in der Demo sehen kann](#was-man-in-der-demo-sehen-kann)
- [Abläufe im Detail](#abläufe-im-detail)
- [Komponenten](#komponenten)
- [Konfiguration](#konfiguration)
- [Sicherheitskonzept](#sicherheitskonzept)
- [Lokale Entwicklung (uv, ruff, npm)](#lokale-entwicklung-uv-ruff-npm)
- [Projektstruktur](#projektstruktur)
- [Fehlerbehebung](#fehlerbehebung)
- [Weg nach Azure (Entra ID und ACA)](#weg-nach-azure-entra-id-und-aca)
- [Bewusste Vereinfachungen](#bewusste-vereinfachungen)
- [Weiterführende Links](#weiterführende-links)

---

## Warum ein BFF?

Für die Authentifizierung einer SPA gibt es drei gängige Muster:

| Muster | Wer macht den Login? | Wo liegen die Tokens? | Risiko bei XSS |
|---|---|---|---|
| **SPA als Public Client** (z. B. MSAL.js) | die SPA im Browser | Access und Refresh Token im Browser | Angreifer kann alle Tokens stehlen und von überall nutzen |
| **Token-Mediating Backend** | ein Backend (Confidential Client) | Refresh Token im Backend, Access Token im Browser | Angreifer kann Access Tokens stehlen und sich laufend neue holen |
| **BFF** (dieses Beispiel) | der BFF (Confidential Client) | alle Tokens serverseitig, Browser hat nur ein Cookie | Angreifer kann nur im offenen Tab über den BFF agieren, nichts mitnehmen |

Ein BFF verhindert XSS nicht. Er begrenzt aber den Schaden: Es gibt im Browser nichts, was ein
Angreifer stehlen und später oder woanders verwenden könnte. Zusätzlich hat der BFF die volle
Kontrolle über erlaubte Routen, kann Sessions zentral beenden und alle Zugriffe protokollieren.

Das IETF-Dokument *OAuth 2.0 for Browser-Based Applications* beschreibt den BFF als die
sicherste der drei Varianten.

---

## Architektur

```mermaid
flowchart LR
    B["Browser<br/>Svelte-SPA<br/>(nur HttpOnly-Cookie)"]
    subgraph extern["öffentlich erreichbar"]
        W["web :8100<br/>FastAPI: SPA-Dateien + BFF"]
        K["Keycloak :8180<br/>Identity Provider"]
    end
    subgraph intern["nur intern erreichbar"]
        A["api<br/>FastAPI, prüft JWT"]
        P[("Postgres<br/>Sessions")]
    end
    B -- "Cookie + X-CSRF" --> W
    B -. "Login-Seite" .-> K
    W -- "Code gegen Tokens tauschen,<br/>Refresh, JWKS" --> K
    W -- "verschlüsselte Tokens" --> P
    W -- "Bearer-Token" --> A
    A -. "JWKS" .-> K
```

| Dienst | Lokal erreichbar | Aufgabe | Entspricht in Azure |
|---|---|---|---|
| `web` | http://localhost:8100 | liefert die SPA aus, ist der BFF | Container App mit **external ingress** |
| `api` | nur im Docker-Netz | Fachlogik, prüft Access Tokens | Container App mit **internal ingress** |
| `postgres` | nur im Docker-Netz | Session-Store des BFF | Azure Database for PostgreSQL |
| `keycloak` | http://localhost:8180 | Identity Provider (OIDC) | Entra ID |

Wichtige Eigenschaften:

- **Same Origin:** SPA und BFF laufen im selben Container unter derselben Origin. Es gibt kein
  CORS, und das Session-Cookie kann `SameSite=Lax` sein.
- **Ein einziger Einstiegspunkt:** Die API ist von außen nicht erreichbar, nur über den BFF.
- **Zero Trust:** Die API vertraut dem BFF nicht blind, sondern prüft jedes Token selbst.

---

## Schnellstart

### Voraussetzungen

- Docker mit Docker Compose v2
- freie Ports **8100** (Web) und **8180** (Keycloak)

Für die lokale Entwicklung außerhalb von Docker zusätzlich:
[uv](https://docs.astral.sh/uv/) und Node.js 22 oder neuer.

### Starten

```bash
docker compose -p bff-demo up -d --build
```

Keycloak braucht nach dem Start etwa 20 bis 30 Sekunden. Danach:

1. http://localhost:8100 öffnen
2. auf **Anmelden** klicken
3. mit dem Testnutzer `alice` / Passwort `alice` anmelden

Die Keycloak-Admin-Konsole ist unter http://localhost:8180 erreichbar (`admin` / `admin`).

> **Hinweis:** Alle Zugangsdaten, Secrets und Schlüssel in diesem Repository sind
> ausschließlich für die lokale Entwicklung gedacht.

### Logs ansehen

```bash
docker compose -p bff-demo logs -f web api
```

### Stoppen und aufräumen

```bash
docker compose -p bff-demo down -v
```

`-v` löscht auch das Postgres-Volume, also alle Sessions.

---

## Was man in der Demo sehen kann

Nach dem Login zeigt die Oberfläche drei Dinge:

1. **Todos:** Anlegen und Anzeigen von Todos. Jeder Aufruf geht von der SPA an `/api/todos`
   beim BFF, der ihn mit Bearer-Token an die interne API weiterleitet.
2. **`document.cookie` ist leer:** Das Session-Cookie ist `HttpOnly` und für JavaScript
   unsichtbar, also auch für eingeschleusten Schadcode.
3. **Claims der API:** Der Button zeigt, was die API im Access Token sieht, z. B.
   `aud: demo-api` (für wen das Token ausgestellt ist) und `azp: demo-bff` (wer es angefordert hat).

Im Browser findet man an keiner Stelle ein Token: weder im Local Storage noch im Session
Storage, in Cookies (für JavaScript) oder in Netzwerk-Antworten.

---

## Abläufe im Detail

### Login (Authorization Code Flow mit PKCE)

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (SPA)
    participant W as BFF
    participant K as Keycloak
    participant P as Postgres

    B->>W: GET /bff/login?returnUrl=/
    W->>W: state, nonce, PKCE-Verifier erzeugen
    W-->>B: 302 zu Keycloak + verschlüsseltes Login-Cookie
    B->>K: Login-Seite, Nutzer meldet sich an
    K-->>B: 302 zu /bff/callback?code=…&state=…
    B->>W: GET /bff/callback (mit Login-Cookie)
    W->>W: state prüfen
    W->>K: POST /token (code, code_verifier, Client-Secret)
    K-->>W: Access, Refresh und ID Token
    W->>W: ID Token prüfen (Signatur, iss, aud, nonce)
    W->>P: Session anlegen (Tokens verschlüsselt)
    W-->>B: 302 zu returnUrl + HttpOnly-Session-Cookie
```

- **`state`** schützt vor CSRF im Login-Ablauf.
- **`nonce`** bindet das ID Token an genau diese Login-Anfrage.
- **PKCE** stellt sicher, dass nur derjenige den Code eintauschen kann, der den Login begonnen hat.
- Der Zwischenstand (state, nonce, Verifier, Rücksprungziel) liegt **verschlüsselt in einem
  kurzlebigen Cookie** (10 Minuten). Dafür braucht es keine Datenbank.

### API-Aufruf über den BFF

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (SPA)
    participant W as BFF
    participant P as Postgres
    participant K as Keycloak
    participant A as API

    B->>W: GET /api/todos (Cookie, X-CSRF: 1)
    W->>W: X-CSRF-Header prüfen
    W->>P: Session laden, Tokens entschlüsseln
    alt Access Token läuft in weniger als 30 s ab
        W->>K: POST /token (grant_type=refresh_token)
        K-->>W: neue Tokens
        W->>P: Tokens aktualisieren
    end
    W->>A: GET /todos (Authorization: Bearer …)
    A->>A: JWT prüfen (Signatur, iss, aud, exp)
    A-->>W: 200 + JSON
    W-->>B: 200 + JSON
```

Die SPA merkt vom Token-Refresh nichts. Schlägt der Refresh fehl (z. B. weil die
Keycloak-Session abgelaufen ist), löscht der BFF die Session und antwortet mit `401`. Die SPA
zeigt dann wieder den Anmelden-Button.

### Logout

1. Die SPA ruft `POST /bff/logout` mit dem Header `X-CSRF: 1` auf.
2. Der BFF löscht die Session in Postgres und das Cookie.
3. Der BFF gibt die Logout-URL von Keycloak zurück (mit `id_token_hint`).
4. Die SPA leitet dorthin weiter. Keycloak beendet seine eigene Session und springt zurück zu
   `http://localhost:8100/`.

---

## Komponenten

### `web`: SPA + BFF

Ein Container mit zwei Teilen:

- **SPA** (`web/spa`): Svelte 5 mit Vite, ohne SvelteKit und ohne Auth-Library. Alles, was die
  SPA über Authentifizierung wissen muss, steht in [`web/spa/src/bff.js`](web/spa/src/bff.js).
- **BFF** (`web/bff`): FastAPI. Der OIDC-Ablauf ist bewusst ohne Auth-Framework geschrieben,
  damit jeder Schritt im Code nachvollziehbar ist.

Endpunkte des BFF:

| Methode | Pfad | Zweck | CSRF-Header nötig |
|---|---|---|---|
| `GET` | `/bff/login?returnUrl=…` | startet den Login, leitet zu Keycloak | nein (Navigation) |
| `GET` | `/bff/callback` | Rücksprung von Keycloak, legt Session an | nein (Navigation) |
| `GET` | `/bff/me` | Login-Status und Nutzerdaten, **ohne Tokens** | nein (nur lesend) |
| `POST` | `/bff/logout` | beendet die Session, liefert Logout-URL | ja |
| `GET`, `POST`, `PUT`, `PATCH`, `DELETE` | `/api/{pfad}` | Proxy zur internen API mit Bearer-Token | ja |
| `GET` | `/` | statische Dateien der SPA | nein |

Code-Aufteilung:

| Datei | Inhalt |
|---|---|
| [`app/main.py`](web/bff/app/main.py) | Endpunkte, Cookies, CSRF-Prüfung, Proxy, Security-Header |
| [`app/oidc.py`](web/bff/app/oidc.py) | PKCE, Authorize-URL, Code-Tausch, Refresh, ID-Token-Prüfung |
| [`app/session_store.py`](web/bff/app/session_store.py) | Sessions in Postgres, Verschlüsselung |
| [`app/config.py`](web/bff/app/config.py) | Konfiguration aus Umgebungsvariablen |

### `api`: Resource Server

FastAPI-Anwendung in [`api/main.py`](api/main.py). Sie macht **keinen Login**, sondern prüft
bei jedem Request das Bearer-Token:

- Signatur über die öffentlichen Schlüssel von Keycloak (JWKS, gecacht)
- `iss` = `http://localhost:8180/realms/demo`
- `aud` = `demo-api`
- `exp` und `iat` vorhanden und gültig

Endpunkte: `GET /health`, `GET /me` (zeigt Claims), `GET /todos`, `POST /todos`.
Die Todos liegen absichtlich nur im Arbeitsspeicher, getrennt pro Nutzer (`sub`).

### `keycloak`: Identity Provider

Der Realm wird beim Start aus [`keycloak/realm-demo.json`](keycloak/realm-demo.json) importiert:

- Realm `demo`, Access-Token-Lebensdauer **5 Minuten** (damit man den Refresh beobachten kann)
- Client `demo-bff`: Confidential Client, nur Authorization Code Flow, PKCE mit `S256` Pflicht,
  Redirect-URI `http://localhost:8100/bff/callback`
- Audience-Mapper, der `demo-api` in die `aud` des Access Tokens schreibt
- Testnutzer `alice` / `alice`

Keycloak ist zweimal erreichbar: Der Browser nutzt `http://localhost:8180`, die Container
`http://keycloak:8180`. Damit der Issuer in den Tokens trotzdem immer gleich ist, ist
`KC_HOSTNAME=http://localhost:8180` gesetzt.

### `postgres`: Session-Store

Der BFF legt beim Start diese Tabelle an:

```sql
CREATE TABLE bff_sessions (
    id_hash     TEXT PRIMARY KEY,      -- SHA-256 der Session-ID aus dem Cookie
    user_sub    TEXT        NOT NULL,
    user_claims JSONB       NOT NULL,  -- Name, E-Mail (keine Tokens)
    tokens      BYTEA       NOT NULL,  -- Fernet-verschlüsselt
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL
);
```

Abgelaufene Sessions löscht der BFF alle 10 Minuten. Warum Postgres und nicht Redis: Für
Sessions reicht Postgres völlig aus, es ist meistens ohnehin vorhanden, und Sessions überleben
Neustarts. Redis lohnt sich erst bei sehr hoher Last.

---

## Konfiguration

### BFF (`web`)

| Variable | Beispiel | Bedeutung |
|---|---|---|
| `PUBLIC_URL` | `http://localhost:8100` | öffentliche Adresse des BFF, daraus wird die Redirect-URI gebildet |
| `OIDC_ISSUER` | `http://localhost:8180/realms/demo` | erwarteter Issuer im ID Token |
| `OIDC_PUBLIC_BASE` | `http://localhost:8180/realms/demo` | Basis für Endpunkte, die der Browser aufruft (Login, Logout) |
| `OIDC_INTERNAL_BASE` | `http://keycloak:8180/realms/demo` | Basis für Endpunkte, die nur der BFF aufruft (Token, JWKS) |
| `OIDC_CLIENT_ID` | `demo-bff` | Client-ID |
| `OIDC_CLIENT_SECRET` | `demo-bff-secret` | Client-Secret (in Azure: Managed Identity statt Secret) |
| `OIDC_SCOPE` | `openid profile email` | angeforderte Scopes (Standardwert) |
| `API_BASE_URL` | `http://api:8000` | interne Adresse der API |
| `DATABASE_URL` | `postgresql://bff:bff@postgres:5432/bff` | Postgres-Verbindung |
| `TOKEN_ENCRYPTION_KEY` | 32 Byte, urlsafe Base64 | Fernet-Schlüssel für Tokens und Login-Cookie |
| `COOKIE_SECURE` | `false` | `true` bei HTTPS: setzt `Secure` und das Präfix `__Host-` |
| `SESSION_LIFETIME_SECONDS` | `28800` | maximale Session-Dauer (Standard: 8 Stunden) |
| `STATIC_DIR` | `/app/static` | Verzeichnis mit der gebauten SPA |

Einen neuen Verschlüsselungsschlüssel erzeugen:

```bash
python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

### API (`api`)

| Variable | Beispiel | Bedeutung |
|---|---|---|
| `OIDC_ISSUER` | `http://localhost:8180/realms/demo` | erwarteter Issuer |
| `OIDC_JWKS_URL` | `http://keycloak:8180/realms/demo/protocol/openid-connect/certs` | öffentliche Signaturschlüssel |
| `API_AUDIENCE` | `demo-api` | erwartete Audience |

---

## Sicherheitskonzept

| Maßnahme | Umsetzung | Schützt gegen |
|---|---|---|
| Keine Tokens im Browser | Tokens nur im BFF und verschlüsselt in Postgres | Token-Diebstahl per XSS |
| `HttpOnly`-Cookie | Session-Cookie für JavaScript unlesbar | Session-Diebstahl per XSS |
| `SameSite=Lax` | Cookie wird bei Cross-Site-Requests (außer Navigation) nicht mitgeschickt | CSRF |
| Pflicht-Header `X-CSRF: 1` | fremde Seiten können eigene Header nicht ohne CORS-Freigabe setzen | CSRF, auch bei Top-Level-Navigation |
| `Secure` + `__Host-` (mit HTTPS) | Cookie nur über HTTPS, nur für exakt diesen Host | Abhören, Cookie-Injection über Subdomains |
| PKCE, `state`, `nonce` | Standard-Absicherung des Code Flows | Code-Abfangen, Login-CSRF, Replay |
| Confidential Client | Code-Tausch nur mit Client-Secret | Missbrauch gestohlener Codes |
| Hash der Session-ID in der DB | im Cookie steht die ID, in der DB nur ihr SHA-256 | Übernahme von Sessions nach DB-Leak |
| Verschlüsselte Tokens | Fernet (AES-128-CBC + HMAC-SHA256) | Token-Diebstahl nach DB-Leak |
| Content Security Policy | nur Skripte und Styles von der eigenen Origin | XSS (eigentliche Erstverteidigung) |
| Rücksprungziel prüfen | nur relative Pfade erlaubt | Open Redirect |
| API intern + JWT-Prüfung | API nicht öffentlich und prüft trotzdem jedes Token | direkte Angriffe, seitliche Bewegung im Netz |
| Nicht-Root-Container | Prozesse laufen als `nonroot` | Ausbruch aus dem Container |

Lokal läuft alles über `http`, deshalb ist `COOKIE_SECURE=false` gesetzt. In jeder
echten Umgebung muss HTTPS verwendet und `COOKIE_SECURE=true` gesetzt werden.

---

## Lokale Entwicklung (uv, ruff, npm)

Die beiden Python-Projekte (`api` und `web/bff`) sind eigenständige
[uv](https://docs.astral.sh/uv/)-Projekte mit eigener `pyproject.toml` und eigenem `uv.lock`.
Sie sind bewusst kein gemeinsamer uv-Workspace, weil jedes Projekt sein eigenes Docker-Image
mit eigenem Build-Kontext hat.

### Python-Abhängigkeiten

```bash
cd api        # oder: cd web/bff
uv sync       # legt .venv an, inklusive Dev-Abhängigkeiten (ruff)
```

Abhängigkeit hinzufügen oder aktualisieren:

```bash
uv add <paket>
uv lock --upgrade
```

### Linting und Formatierung mit ruff

Die Regeln stehen zentral in [`ruff.toml`](ruff.toml) im Wurzelverzeichnis und gelten für
beide Projekte (unter anderem pyflakes, isort, bugbear, bandit, FastAPI- und async-Regeln).

```bash
cd api        # oder: cd web/bff
uv run ruff check .          # Linting
uv run ruff check --fix .    # automatisch korrigieren
uv run ruff format .         # formatieren
uv run ruff format --check . # nur prüfen (z. B. in CI)
```

### SPA

```bash
cd web/spa
npm install
npm run build   # Ergebnis in web/spa/dist
```

Die SPA ist auf den BFF unter derselben Origin angewiesen. Am einfachsten testet man sie
deshalb über `docker compose`. Nach Änderungen genügt:

```bash
docker compose -p bff-demo up -d --build web
```

### Docker-Images

Beide Python-Images folgen dem empfohlenen uv-Muster:

1. **Builder-Stufe** (`ghcr.io/astral-sh/uv:python3.13-trixie-slim`): installiert die
   Abhängigkeiten mit `uv sync --locked --no-install-project` in `/app/.venv`. Der uv-Cache
   liegt in einem Build-Cache-Mount, `pyproject.toml` und `uv.lock` werden nur eingebunden.
2. **Laufzeit-Stufe** (`python:3.13-slim-trixie`): kopiert nur das fertige `.venv` und den
   Code. uv selbst ist im fertigen Image nicht enthalten.

Das `web`-Image hat zusätzlich eine Node-Stufe, die die SPA baut. Der BFF liefert das Ergebnis
als statische Dateien aus.

---

## Projektstruktur

```
.
├── docker-compose.yml          alle Dienste, Ports, Umgebungsvariablen
├── ruff.toml                   gemeinsame ruff-Konfiguration
├── keycloak/
│   └── realm-demo.json         Realm, Client demo-bff, Testnutzer alice
├── api/
│   ├── Dockerfile              uv-Builder + schlankes Laufzeit-Image
│   ├── pyproject.toml
│   ├── uv.lock
│   └── main.py                 Resource Server mit JWT-Prüfung
└── web/
    ├── Dockerfile              Node (SPA) + uv-Builder (BFF) + Laufzeit-Image
    ├── bff/
    │   ├── pyproject.toml
    │   ├── uv.lock
    │   └── app/
    │       ├── main.py         Endpunkte, Cookies, Proxy, Security-Header
    │       ├── oidc.py         Code Flow mit PKCE, Refresh, ID-Token-Prüfung
    │       ├── session_store.py  Sessions in Postgres
    │       └── config.py       Konfiguration
    └── spa/
        ├── package.json
        ├── vite.config.js
        ├── index.html
        └── src/
            ├── main.js
            ├── App.svelte      Oberfläche
            ├── bff.js          gesamte Auth-Logik der SPA
            └── app.css
```

---

## Fehlerbehebung

**`port is already allocated`**
Ein anderer Dienst nutzt Port 8100 oder 8180. Entweder diesen Dienst stoppen oder die Ports in
`docker-compose.yml` ändern. Bei Keycloak müssen dann `KC_HOSTNAME`, `KC_HTTP_PORT`, alle
`OIDC_*`-URLs und der Port-Eintrag zusammen angepasst werden. Beim Web-Port zusätzlich
`PUBLIC_URL` sowie `redirectUris` und `post.logout.redirect.uris` in `keycloak/realm-demo.json`.
Nach Änderungen am Realm `docker compose -p bff-demo down` und neu starten, damit Keycloak den
Realm neu importiert.

**Login führt zu „Invalid parameter: redirect_uri“**
Die Redirect-URI des BFF (`PUBLIC_URL` + `/bff/callback`) stimmt nicht mit `redirectUris` im
Realm überein.

**„Login fehlgeschlagen“ nach dem Rücksprung**
Meist passt der Issuer nicht. In den Logs nachsehen:
`docker compose -p bff-demo logs web`. `OIDC_ISSUER` muss exakt dem `iss` im Token entsprechen,
also der Adresse, unter der der Browser Keycloak aufruft.

**„Login abgelaufen, bitte erneut versuchen“**
Zwischen Klick auf Anmelden und Rücksprung lagen mehr als 10 Minuten, oder das Login-Cookie
fehlt (z. B. weil Cookies blockiert sind).

**Direkt nach dem Start funktioniert der Login nicht**
Keycloak startet noch. Mit `docker compose -p bff-demo logs -f keycloak` warten, bis
`Running the server in development mode` erscheint.

**Nach `docker compose down -v` ist man abgemeldet**
Das ist erwartet: Das Volume mit den Sessions wurde gelöscht.

---

## Weg nach Azure (Entra ID und ACA)

Die Architektur bleibt gleich, nur die Bausteine werden ausgetauscht:

| Lokal | Azure |
|---|---|
| Keycloak | Entra ID |
| `web` mit Port 8100 | Container App mit external ingress und HTTPS |
| `api` ohne Port | Container App mit internal ingress |
| Postgres-Container | Azure Database for PostgreSQL (Flexible Server) |
| Client-Secret in `docker-compose.yml` | user-assigned Managed Identity mit Federated Identity Credential |
| `TOKEN_ENCRYPTION_KEY` in `docker-compose.yml` | Secret in Key Vault, gelesen über Managed Identity |

Schritte:

1. **App-Registrierung in Entra ID**
   - Plattform „Web“, Redirect-URI `https://<web-app>/bff/callback`,
     Front-Channel-Logout-URL nach Bedarf.
   - Unter „Expose an API“ die App-ID-URI `api://<client-id>` und den Scope `access_as_user`
     anlegen. Eine Registrierung reicht für BFF und API: Der BFF meldet sich damit an und
     fordert Tokens für den eigenen Scope an. Zwei getrennte Registrierungen lohnen sich erst,
     wenn weitere Clients die API nutzen.
2. **BFF konfigurieren**
   - `OIDC_ISSUER=https://login.microsoftonline.com/<tenant-id>/v2.0`
   - Die Endpunkte stehen im Discovery-Dokument
     `https://login.microsoftonline.com/<tenant-id>/v2.0/.well-known/openid-configuration`.
     `config.py` enthält derzeit Keycloak-Pfade, die dafür angepasst oder aus dem
     Discovery-Dokument gelesen werden müssen.
   - `OIDC_SCOPE="openid profile email offline_access api://<client-id>/access_as_user"`
   - `COOKIE_SECURE=true`
3. **API konfigurieren**
   - `API_AUDIENCE` auf die `aud` der Entra-Access-Tokens setzen (je nach Token-Version die
     Client-ID oder `api://<client-id>`).
   - `OIDC_JWKS_URL` aus dem Discovery-Dokument (`jwks_uri`).
   - Optional zusätzlich den Scope `scp` prüfen.
4. **Ohne Client-Secret**
   Eine user-assigned Managed Identity an die `web`-App hängen und in der App-Registrierung als
   Federated Identity Credential eintragen. Der BFF authentifiziert sich dann mit einem
   Token der Managed Identity statt mit einem Secret. Alternativ bietet sich MSAL Python an,
   das diese Variante unterstützt.
5. **Secrets**
   `TOKEN_ENCRYPTION_KEY` und die Datenbank-Zugangsdaten aus Key Vault beziehen, idealerweise
   die Datenbank-Anmeldung ebenfalls über Entra ID statt Passwort.

---

## Bewusste Vereinfachungen

Damit das Beispiel übersichtlich bleibt, fehlen einige Dinge, die in Produktion dazugehören:

- **Todos im Arbeitsspeicher:** Sie gehen bei jedem Neustart der API verloren.
- **Paralleler Refresh:** Zwei gleichzeitige Requests mit abgelaufenem Token erneuern beide das
  Token. Bei Keycloak ist das unkritisch. Mit Refresh-Token-Rotation (z. B. bei Entra ID für
  SPAs) bräuchte es eine Sperre pro Session.
- **Kein Rate Limiting** und kein Audit-Log im BFF.
- **Kein Back-Channel-Logout:** Meldet sich der Nutzer direkt bei Keycloak ab, bleibt die
  BFF-Session bis zum nächsten fehlgeschlagenen Refresh bestehen.
- **Keine Tests und keine CI-Pipeline.**
- **Keycloak im Dev-Modus** (`start-dev`) mit eingebetteter Datenbank.
- **Kein HTTPS lokal**, deshalb ohne `Secure`-Cookie und ohne `__Host-`-Präfix.

---

## Weiterführende Links

- [OAuth 2.0 for Browser-Based Applications (IETF)](https://datatracker.ietf.org/doc/draft-ietf-oauth-browser-based-apps/)
- [OAuth 2.0 Security Best Current Practice (RFC 9700)](https://www.rfc-editor.org/rfc/rfc9700)
- [PKCE (RFC 7636)](https://www.rfc-editor.org/rfc/rfc7636)
- [uv: Verwendung mit Docker](https://docs.astral.sh/uv/guides/integration/docker/)
- [ruff: Regeln](https://docs.astral.sh/ruff/rules/)
- [Keycloak: Hostname-Konfiguration](https://www.keycloak.org/server/hostname)
- [Azure Container Apps: Ingress](https://learn.microsoft.com/azure/container-apps/ingress-overview)
