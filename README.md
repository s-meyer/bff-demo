# BFF-Demo: Svelte-SPA + Python-BFF + Python-API

Ein lokales Beispiel für das **Backend-for-Frontend-Muster (BFF)**. Der Browser bekommt
keinen einzigen Token, nur ein HttpOnly-Session-Cookie. Alle Tokens liegen verschlüsselt
in Postgres und werden nur vom BFF verwendet.

```
Browser (Svelte-SPA)
   │  nur HttpOnly-Cookie, Header X-CSRF: 1
   ▼
web  :8100  ── SPA-Dateien + BFF (FastAPI) ───────► Keycloak :8180 (OIDC)
   │                    │
   │ Bearer-Token       └── Sessions (verschlüsselte Tokens) ──► Postgres (intern)
   ▼
api (intern) ── FastAPI, prüft JWT (iss, aud, exp, Signatur)
```

| Dienst | Erreichbar | Entspricht in Azure Container Apps |
|---|---|---|
| `web` | http://localhost:8100 | App mit external ingress |
| `api` | nur im Docker-Netz | App mit internal ingress |
| `postgres` | nur im Docker-Netz | Azure Database for PostgreSQL |
| `keycloak` | http://localhost:8180 | Entra ID |

## Starten

```bash
docker compose -p bff-demo up -d --build
```

Dann http://localhost:8100 öffnen und mit dem Testnutzer `alice` / Passwort `alice` anmelden.
Die Keycloak-Admin-Konsole ist unter http://localhost:8180 erreichbar (`admin` / `admin`).
Alle Zugangsdaten und Schlüssel in diesem Repo sind **nur für die lokale Entwicklung**.

Stoppen und alles löschen:

```bash
docker compose -p bff-demo down -v
```

## Abläufe

**Login:** `/bff/login` erzeugt `state`, `nonce` und einen PKCE-Verifier, legt sie
verschlüsselt in ein kurzlebiges Cookie und leitet zu Keycloak weiter. Keycloak springt
zu `/bff/callback` zurück. Der BFF tauscht den Code serverseitig gegen Tokens
(Confidential Client mit Secret), prüft das ID-Token, legt die Session in Postgres an und
setzt das Session-Cookie.

**API-Aufruf:** Die SPA ruft `fetch('/api/todos', { headers: { 'X-CSRF': '1' } })` auf.
Der BFF lädt die Session, erneuert das Access Token bei Bedarf über den Refresh Token,
setzt `Authorization: Bearer …` und leitet an die interne API weiter.

**Logout:** `POST /bff/logout` löscht die Session in Postgres und das Cookie und gibt die
Logout-URL von Keycloak zurück, zu der die SPA weiterleitet.

## Sicherheitsdetails

- **Session-Cookie:** `HttpOnly`, `SameSite=Lax`, mit `COOKIE_SECURE=true` zusätzlich
  `Secure` und Präfix `__Host-`. `document.cookie` bleibt in der SPA leer.
- **CSRF:** `SameSite=Lax` plus Pflicht-Header `X-CSRF: 1` für `/api/*` und Logout.
- **Session-Store:** In Postgres steht nur der SHA-256-Hash der Session-ID. Die Tokens
  sind mit Fernet verschlüsselt. Abgelaufene Sessions räumt der BFF alle 10 Minuten auf.
- **API:** prüft jedes Token selbst (Signatur über JWKS, `iss`, `aud = demo-api`, `exp`),
  obwohl sie nur intern erreichbar ist.
- **CSP:** Der BFF setzt eine strenge Content Security Policy als Schutz gegen XSS.

## Projektstruktur

```
docker-compose.yml
keycloak/realm-demo.json     Realm "demo", Client "demo-bff", Nutzer "alice"
api/main.py                  Resource Server mit JWT-Prüfung
web/Dockerfile               baut erst die SPA, dann das Python-Image
web/bff/app/main.py          BFF-Endpunkte, Proxy, Cookies, CSP
web/bff/app/oidc.py          Code Flow mit PKCE, Refresh, ID-Token-Prüfung
web/bff/app/session_store.py Sessions in Postgres
web/spa/src/bff.js           alles, was die SPA über Auth wissen muss
web/spa/src/App.svelte       Oberfläche
```

## Später: Umstieg auf Entra ID und ACA

- Eine App-Registrierung (Web, Redirect-URI `https://<app>/bff/callback`), die zugleich den
  Scope `api://<client-id>/access_as_user` bereitstellt. Die API prüft `aud` auf diese Registrierung.
- `OIDC_*`-Variablen auf Entra ID umstellen. Die Endpunkte stehen im Discovery-Dokument
  `https://login.microsoftonline.com/<tenant>/v2.0/.well-known/openid-configuration`.
  Als `OIDC_SCOPE` zusätzlich `api://<client-id>/access_as_user offline_access` anfordern.
- Statt Client Secret: user-assigned Managed Identity mit Federated Identity Credential.
- `TOKEN_ENCRYPTION_KEY` und weitere Secrets aus Key Vault, `COOKIE_SECURE=true`.
