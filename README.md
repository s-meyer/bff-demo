# BFF Demo: Svelte SPA + Python BFF + Python API

A runnable, local example of the **Backend for Frontend (BFF) pattern** for authenticating
single-page applications.

The core idea: **the browser never receives a single token.** It only gets an `HttpOnly`
session cookie. Login, token storage, token refresh and calling the API all happen
server-side in the BFF. The actual API is only reachable internally and still validates every
token itself.

The setup is designed to map as directly as possible onto **Azure Container Apps (ACA)** with
**Entra ID** later on. Locally, **Keycloak** plays the role of the identity provider.

New to the pattern? [docs/authentication-flow.md](docs/authentication-flow.md) walks through
the whole flow step by step, in plain words and with the matching code snippets.

---

## Contents

- [Why a BFF?](#why-a-bff)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [What the demo shows](#what-the-demo-shows)
- [Flows in detail](#flows-in-detail)
- [Components](#components)
- [Configuration](#configuration)
- [Security model](#security-model)
- [Local development (uv, ruff, npm)](#local-development-uv-ruff-npm)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Path to Azure (Entra ID and ACA)](#path-to-azure-entra-id-and-aca)
- [Deliberate simplifications](#deliberate-simplifications)
- [Further reading](#further-reading)

---

## Why a BFF?

There are three common patterns for authenticating an SPA:

| Pattern | Who performs the login? | Where do the tokens live? | Impact of XSS |
|---|---|---|---|
| **SPA as public client** (e.g. MSAL.js) | the SPA in the browser | access and refresh token in the browser | attacker can steal all tokens and use them from anywhere |
| **Token-mediating backend** | a backend (confidential client) | refresh token in the backend, access token in the browser | attacker can steal access tokens and keep fetching new ones |
| **BFF** (this example) | the BFF (confidential client) | all tokens server-side, the browser only has a cookie | attacker can only act through the BFF while the tab is open, nothing can be taken away |

A BFF does not prevent XSS. It limits the damage: there is nothing in the browser an attacker
could steal and use later or elsewhere. In addition, the BFF fully controls which routes are
allowed, can terminate sessions centrally and can log every access.

The IETF document *OAuth 2.0 for Browser-Based Applications* describes the BFF as the most
secure of the three options.

### Why a separate BFF instead of authentication inside the API?

The API could perform the same flow itself: sign the user in, keep the tokens server-side and
give the browser only an `HttpOnly` cookie. The API would then *be* the BFF. **In terms of
token protection this is just as secure**, because the browser still holds nothing an attacker
could steal.

A separate BFF adds security through **defense in depth**. The term comes from military
strategy and describes a security design with several independent layers of protection,
instead of relying on a single one. If one layer fails (because of a bug, a misconfiguration
or a new attack), the next layer still stops or at least limits the attack. No single layer
has to be perfect.

In this example, the layers are:

1. **Network:** the API is only reachable internally, the BFF is the only entry point.
2. **Session:** the BFF only accepts requests with a valid session cookie and the CSRF header.
3. **Token:** the API validates every access token itself (signature, issuer, audience,
   expiry), even for requests coming from the BFF.
4. **Browser:** a strict Content Security Policy makes XSS harder in the first place.

Compared with authentication inside the API:

| | API handles authentication itself | Separate BFF (this example) |
|---|---|---|
| Reachable from the internet | the entire API including all business logic | only the BFF: login, session and proxy |
| Protection layers | one (cookie session) | two (session in the BFF and JWT validation in the API) |
| Impact of a vulnerability in the API | directly exploitable from the internet | an attacker first has to get through the BFF |
| Where tokens, client secret and encryption key live | in the same process as the business logic | only in the small BFF; the API knows no secrets |
| CSRF protection | every API endpoint has to take care of it | handled centrally in the BFF |
| Other clients (mobile app, services) | need a second authentication mechanism (bearer tokens) | use the API directly with JWTs |

The most important point is the **attack surface**. The business logic is usually the largest
and most frequently changed part of the code, and that is where most vulnerabilities appear.
With a separate BFF it is not directly reachable, and the component holding secrets and tokens
is small and rarely changes.

To be fair, the difference is **moderate, not fundamental**. A single API with a proper
session cookie, same origin and CSRF protection is a solid and common design (the classic
server-rendered web app or monolith works this way). A separate BFF pays off mainly when there
are several APIs, when the API also serves other clients, or when two independent security
layers are explicitly wanted. The price is one more component to build and operate.

### Why not just a reverse proxy (ACA ingress or nginx)?

A reverse proxy forwards requests, but it does not sign users in and does not hold tokens.
Without that part, the SPA would have to obtain tokens itself (e.g. with MSAL.js), which brings
the tokens back into the browser.

**ACA ingress.** The ingress of Azure Container Apps is a managed Envoy. It handles TLS,
custom domains, IP restrictions, client certificates (mTLS), CORS, session affinity and
traffic splitting. With
[rule-based routing](https://learn.microsoft.com/en-us/azure/container-apps/rule-based-routing)
it can also route by path prefix to different apps, e.g. `/` to `web` and `/api` to `api`,
including path rewriting. However, it offers no login, no session and no JWT validation, and
custom Envoy filters cannot be added. Using it to route `/api` would therefore replace only
the proxy part of the BFF, while the session and token handling would be missing. In addition,
a route to an app with internal ingress makes that app publicly reachable, so the API would no
longer be internal.

The ACA ingress is a good network layer *in front of* the BFF (TLS, domain, IP restrictions),
but not a replacement for it. There should be no route that targets the API directly.

**nginx.** Open-source nginx is a reverse proxy without built-in OIDC, so on its own it has
the same gap. It only becomes a BFF in combination with an OIDC component such as
[oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/) (or the commercial NGINX Plus
OIDC module), and even then CSRF protection for API calls and secure cookie settings have to be
configured explicitly.

**nginx vs. ACA ingress.** Without OIDC, both play the same role, and the security difference
is minimal. nginx is a container you operate yourself (behind the ACA ingress, which is always
in front). Behind nginx the API keeps internal ingress and has no public hostname, whereas an
ACA route makes it publicly reachable. In terms of security this is not a real gain:

- If nginx forwards everything under `/api/`, exactly the same API endpoints are reachable as
  through an ACA route with the prefix `/api`. The attack surface is the same.
- "Internal" does not mean isolated: in both cases the API stays reachable for every other app
  in the ACA environment.
- In both cases the actual protection is the JWT validation in the API.

nginx only makes a real difference if it also filters, e.g. with a path allowlist, rate
limiting or header checks. The ACA route can only forward by path prefix.

---

## Architecture

```mermaid
flowchart LR
    B["Browser<br/>Svelte SPA<br/>(HttpOnly cookie only)"]
    subgraph public["publicly reachable"]
        W["web :8100<br/>FastAPI: SPA files + BFF"]
        K["Keycloak :8180<br/>identity provider"]
    end
    subgraph internal["internal only"]
        A["api<br/>FastAPI, validates JWT"]
        P[("Postgres<br/>sessions")]
    end
    B -- "cookie + X-CSRF" --> W
    B -. "login page" .-> K
    W -- "code exchange,<br/>refresh, JWKS" --> K
    W -- "encrypted tokens" --> P
    W -- "bearer token" --> A
    A -. "JWKS" .-> K
```

| Service | Reachable locally | Responsibility | Azure equivalent |
|---|---|---|---|
| `web` | http://localhost:8100 | serves the SPA, acts as the BFF | container app with **external ingress** |
| `api` | Docker network only | business logic, validates access tokens | container app with **internal ingress** |
| `postgres` | Docker network only | the BFF's session store | Azure Database for PostgreSQL |
| `keycloak` | http://localhost:8180 | identity provider (OIDC) | Entra ID |

Key properties:

- **Same origin:** SPA and BFF run in the same container under the same origin. There is no
  CORS, and the session cookie can use `SameSite=Strict`.
- **Single entry point:** the API cannot be reached from outside, only through the BFF.
- **Zero trust:** the API does not blindly trust the BFF but validates every token itself.

---

## Quick start

### Prerequisites

- Docker with Docker Compose v2
- free ports **8100** (web) and **8180** (Keycloak)

For local development outside Docker you also need
[uv](https://docs.astral.sh/uv/) and Node.js 22 or newer.

### Start

```bash
docker compose -p bff-demo up -d --build
```

Keycloak needs about 20 to 30 seconds after startup. Then:

1. open http://localhost:8100
2. click **Sign in**
3. sign in with the test user `alice` / password `alice`

The Keycloak admin console is available at http://localhost:8180 (`admin` / `admin`).

> **Note:** All credentials, secrets and keys in this repository are intended for local
> development only.

### View logs

```bash
docker compose -p bff-demo logs -f web api
```

### Stop and clean up

```bash
docker compose -p bff-demo down -v
```

`-v` also removes the Postgres volume, i.e. all sessions.

---

## What the demo shows

After signing in, the UI shows three things:

1. **Todos:** create and list todos. Every call goes from the SPA to `/api/todos` on the BFF,
   which forwards it to the internal API with a bearer token.
2. **`document.cookie` is empty:** the session cookie is `HttpOnly` and invisible to
   JavaScript, including injected malicious code.
3. **API claims:** the button shows what the API sees in the access token, e.g.
   `aud: demo-api` (who the token was issued for) and `azp: demo-bff` (who requested it).

You will not find a token anywhere in the browser: not in local storage, not in session
storage, not in cookies (as far as JavaScript can see) and not in any network response.

---

## Flows in detail

The diagrams below give the overview. For a step-by-step explanation with code snippets, see
[docs/authentication-flow.md](docs/authentication-flow.md).

### Login (authorization code flow with PKCE)

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (SPA)
    participant W as BFF
    participant K as Keycloak
    participant P as Postgres

    B->>W: GET /bff/login?returnUrl=/
    W->>W: Authlib creates state, nonce, PKCE verifier
    W-->>B: 302 to Keycloak + signed login cookie
    B->>K: login page, user signs in
    K-->>B: 302 to /bff/callback?code=…&state=…
    B->>W: GET /bff/callback (with login cookie)
    W->>W: Authlib checks state
    W->>K: POST /token (code, code_verifier, client secret)
    K-->>W: access, refresh and ID token
    W->>W: Authlib validates ID token (signature, iss, aud, exp, nonce)
    W->>P: create session (tokens encrypted)
    W-->>B: 302 to returnUrl + HttpOnly session cookie
```

- **`state`** protects the login flow against CSRF.
- **`nonce`** binds the ID token to exactly this login request.
- **PKCE** ensures that only whoever started the login can redeem the code.
- The in-progress state (state, nonce, verifier, return target) is kept in a **signed,
  short-lived HttpOnly cookie** (10 minutes), via Starlette's `SessionMiddleware`, which
  Authlib uses for this. No database is needed for that. Signed means tamper-proof, not
  encrypted; the cookie is deleted again in the callback.

#### Why PKCE even though the BFF has a client secret?

PKCE was originally designed for public clients (apps without a client secret). Today it is
recommended for **all** clients, including confidential clients like this BFF: RFC 9700
(OAuth 2.0 Security Best Current Practice) recommends it, and OAuth 2.1 makes it mandatory.

The client secret only protects against one attack: someone intercepts a code and tries to
redeem it **themselves** at the token endpoint. PKCE additionally covers two cases:

1. **Authorization code injection.** An attacker steals a code (e.g. from logs, browser
   history, a malicious browser extension or a `Referer` header). Instead of redeeming it
   directly, they inject it into **their own** callback to the BFF:
   `/bff/callback?code=<stolen>`. The genuine BFF would redeem the code with its genuine
   secret, and the attacker would end up with a session as the victim. The secret does not
   help here, because the legitimate client is the one redeeming the code.
   With PKCE this fails: the code is bound to the `code_challenge` from the victim's login,
   but the BFF sends the `code_verifier` from the attacker's login session. They do not match,
   so Keycloak rejects the exchange.
2. **Leaked client secret.** If the secret ever leaks (in a repository, in logs, ...), an
   intercepted code is still useless without the matching verifier, which only exists
   briefly in the login cookie.

The `nonce` also mitigates code injection to some extent, but it is checked by the client,
which is easy to forget or get wrong. PKCE is enforced by the identity provider. That is why
this example uses both.

The cost is minimal: one setting, `code_challenge_method="S256"`, in
[`oidc.py`](web/bff/app/oidc.py). In addition, the realm requires `S256`, so Keycloak rejects
any login without PKCE.

### API call through the BFF

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (SPA)
    participant W as BFF
    participant P as Postgres
    participant K as Keycloak
    participant A as API

    B->>W: GET /api/todos (cookie, X-CSRF: 1)
    W->>W: check X-CSRF header
    W->>P: load session, decrypt tokens
    alt access token expires in less than 30 s
        W->>K: POST /token (grant_type=refresh_token)
        K-->>W: new tokens
        W->>P: update tokens
    end
    W->>A: GET /todos (Authorization: Bearer …)
    A->>A: validate JWT (signature, iss, aud, exp)
    A-->>W: 200 + JSON
    W-->>B: 200 + JSON
```

The SPA never notices the token refresh. If Keycloak rejects the refresh (e.g. because the
Keycloak session has expired), the BFF deletes the session and responds with `401`. The SPA
then shows the sign-in button again. If Keycloak is unreachable or fails with a server error,
the BFF keeps the session and responds with `503`, so a short IdP outage does not sign anyone
out. If the API itself is unreachable, the BFF responds with `502`.

### Logout

1. The SPA calls `POST /bff/logout` with the header `X-CSRF: 1`.
2. The BFF deletes the session in Postgres and clears the cookie.
3. The BFF returns Keycloak's logout URL (including `id_token_hint`).
4. The SPA navigates there. Keycloak ends its own session and redirects back to
   `http://localhost:8100/`.

---

## Components

### `web`: SPA + BFF

One container with two parts:

- **SPA** (`web/spa`): Svelte 5 with Vite, without SvelteKit and without an auth library.
  Everything the SPA needs to know about authentication is in
  [`web/spa/src/bff.js`](web/spa/src/bff.js).
- **BFF** (`web/bff`): FastAPI. The OIDC protocol (discovery, PKCE, state, nonce, code
  exchange, ID token validation, refresh, logout URL) is handled by
  [Authlib](https://docs.authlib.org/), since that is the security-critical part that should
  not be hand-written. Session store, cookies, CSRF check and API proxy are BFF code: there is
  no Python library that provides a complete BFF.

BFF endpoints:

| Method | Path | Purpose | CSRF header required |
|---|---|---|---|
| `GET` | `/bff/login?returnUrl=…` | starts the login, redirects to Keycloak | no (navigation) |
| `GET` | `/bff/callback` | redirect target from Keycloak, creates the session | no (navigation) |
| `GET` | `/bff/me` | login status and user data, **no tokens** | no (read-only) |
| `POST` | `/bff/logout` | ends the session, returns the logout URL | yes |
| `GET`, `POST`, `PUT`, `PATCH`, `DELETE` | `/api/{path}` | proxy to the internal API with bearer token | yes |
| `GET` | `/` | static SPA files | no |

Code layout:

| File | Contents |
|---|---|
| [`app/main.py`](web/bff/app/main.py) | endpoints, cookies, CSRF check, proxy, security headers |
| [`app/oidc.py`](web/bff/app/oidc.py) | Authlib client setup, token refresh, logout URL |
| [`app/session_store.py`](web/bff/app/session_store.py) | sessions in Postgres, encryption |
| [`app/config.py`](web/bff/app/config.py) | configuration from environment variables |

### `api`: resource server

FastAPI application in [`api/main.py`](api/main.py). It performs **no login**; it validates
the bearer token on every request:

- signature using Keycloak's public keys (JWKS, cached)
- `iss` = `http://localhost:8180/realms/demo`
- `aud` = `demo-api`
- `exp` and `iat` present and valid

Endpoints: `GET /health`, `GET /me` (shows claims), `GET /todos`, `POST /todos`.
Todos are intentionally kept in memory only, separated per user (`sub`).

### `keycloak`: identity provider

The realm is imported on startup from [`keycloak/realm-demo.json`](keycloak/realm-demo.json):

- realm `demo`, access token lifetime **5 minutes** (so you can watch the refresh happen)
- client `demo-bff`: confidential client, authorization code flow only, PKCE with `S256`
  required, redirect URI `http://localhost:8100/bff/callback`
- audience mapper that adds `demo-api` to the access token's `aud`
- test user `alice` / `alice`

Keycloak is reachable under two addresses: the browser uses `http://localhost:8180`, the
containers use `http://keycloak:8180`. To keep the issuer in the tokens identical regardless,
`KC_HOSTNAME=http://localhost:8180` is set.

### `postgres`: session store

The BFF creates this table on startup:

```sql
CREATE TABLE bff_sessions (
    id_hash     TEXT PRIMARY KEY,      -- SHA-256 of the session ID from the cookie
    user_sub    TEXT        NOT NULL,
    user_claims JSONB       NOT NULL,  -- name, email (no tokens)
    tokens      BYTEA       NOT NULL,  -- Fernet-encrypted
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL
);
```

The BFF deletes expired sessions every 10 minutes. Why Postgres and not Redis: Postgres is
perfectly sufficient for sessions, is usually already available, and sessions survive
restarts. Redis only pays off under very high load.

---

## Configuration

### BFF (`web`)

| Variable | Example | Meaning |
|---|---|---|
| `PUBLIC_URL` | `http://localhost:8100` | public address of the BFF, used to build the redirect URI |
| `OIDC_METADATA_URL` | `http://keycloak:8180/realms/demo/.well-known/openid-configuration` | discovery document; issuer and all endpoints come from here |
| `OIDC_CLIENT_ID` | `demo-bff` | client ID |
| `OIDC_CLIENT_SECRET` | `demo-bff-secret` | client secret (in Azure: managed identity instead of a secret) |
| `OIDC_SCOPE` | `openid profile email` | requested scopes (default value) |
| `API_BASE_URL` | `http://api:8000` | internal address of the API |
| `DATABASE_URL` | `postgresql://bff:bff@postgres:5432/bff` | Postgres connection |
| `TOKEN_ENCRYPTION_KEY` | 32 bytes, URL-safe Base64 | Fernet key for the tokens in Postgres |
| `LOGIN_STATE_SECRET` | random string | signing key for the short-lived login cookie |
| `COOKIE_SECURE` | `false` | `true` with HTTPS: sets `Secure` and the `__Host-` prefix |
| `SESSION_LIFETIME_SECONDS` | `28800` | maximum session duration (default: 8 hours) |
| `STATIC_DIR` | `/app/static` | directory containing the built SPA |

Generate a new encryption key:

```bash
python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

### API (`api`)

| Variable | Example | Meaning |
|---|---|---|
| `OIDC_ISSUER` | `http://localhost:8180/realms/demo` | expected issuer |
| `OIDC_JWKS_URL` | `http://keycloak:8180/realms/demo/protocol/openid-connect/certs` | public signing keys |
| `API_AUDIENCE` | `demo-api` | expected audience |

---

## Security model

| Measure | Implementation | Protects against |
|---|---|---|
| No tokens in the browser | tokens only in the BFF and encrypted in Postgres | token theft via XSS |
| `HttpOnly` cookie | session cookie unreadable for JavaScript | session theft via XSS |
| `SameSite=Strict` (session cookie) | cookie is never sent on cross-site requests; only the short-lived login cookie is `Lax`, because the IdP redirect back to `/bff/callback` is a cross-site navigation | CSRF |
| Required header `X-CSRF: 1` | other sites cannot set custom headers without a CORS grant | CSRF, including top-level navigations |
| `Secure` + `__Host-` (with HTTPS) | cookie only over HTTPS and only for this exact host | eavesdropping, cookie injection via subdomains |
| PKCE, `state`, `nonce` | standard protection of the code flow | code interception, login CSRF, replay |
| Confidential client | code exchange requires the client secret | misuse of stolen codes |
| Hashed session ID in the DB | the cookie holds the ID, the DB only its SHA-256 | session takeover after a DB leak |
| Encrypted tokens | Fernet (AES-128-CBC + HMAC-SHA256) | token theft after a DB leak |
| Content Security Policy | only scripts and styles from the own origin | XSS (the actual first line of defense) |
| Return target validation | only relative paths allowed | open redirect |
| Internal API + JWT validation | API not public and still validates every token | direct attacks, lateral movement in the network |
| Non-root containers | processes run as `nonroot` | container breakout |

Locally everything runs over `http`, which is why `COOKIE_SECURE=false` is set. Any real
environment must use HTTPS and set `COOKIE_SECURE=true`.

---

## Local development (uv, ruff, npm)

The two Python projects (`api` and `web/bff`) are independent
[uv](https://docs.astral.sh/uv/) projects, each with its own `pyproject.toml` and `uv.lock`.
They are deliberately not a shared uv workspace because each project has its own Docker image
with its own build context.

### Python dependencies

```bash
cd api        # or: cd web/bff
uv sync       # creates .venv, including dev dependencies (ruff)
```

Add or upgrade dependencies:

```bash
uv add <package>
uv lock --upgrade
```

### Linting and formatting with ruff

The rules live centrally in [`ruff.toml`](ruff.toml) in the repository root and apply to both
projects (including pyflakes, isort, bugbear, bandit, FastAPI and async rules).

```bash
cd api        # or: cd web/bff
uv run ruff check .          # lint
uv run ruff check --fix .    # apply automatic fixes
uv run ruff format .         # format
uv run ruff format --check . # check only (e.g. in CI)
```

### SPA

```bash
cd web/spa
npm install
npm run build   # output in web/spa/dist
```

The SPA relies on the BFF being on the same origin, so the easiest way to test it is through
`docker compose`. After changes, this is enough:

```bash
docker compose -p bff-demo up -d --build web
```

### Docker images

Both Python images follow the recommended uv pattern:

1. **Builder stage** (`ghcr.io/astral-sh/uv:python3.13-trixie-slim`): installs the
   dependencies into `/app/.venv` with `uv sync --locked --no-install-project`. The uv cache
   lives in a build cache mount; `pyproject.toml` and `uv.lock` are only bind-mounted.
2. **Runtime stage** (`python:3.13-slim-trixie`): copies only the finished `.venv` and the
   code. uv itself is not part of the final image.

The `web` image additionally has a Node stage that builds the SPA. The BFF serves the result
as static files.

---

## Project structure

```
.
├── docker-compose.yml          all services, ports, environment variables
├── ruff.toml                   shared ruff configuration
├── docs/
│   └── authentication-flow.md  step-by-step walkthrough of the flow with code snippets
├── keycloak/
│   └── realm-demo.json         realm, client demo-bff, test user alice
├── api/
│   ├── Dockerfile              uv builder + slim runtime image
│   ├── pyproject.toml
│   ├── uv.lock
│   └── main.py                 resource server with JWT validation
└── web/
    ├── Dockerfile              Node (SPA) + uv builder (BFF) + runtime image
    ├── bff/
    │   ├── pyproject.toml
    │   ├── uv.lock
    │   └── app/
    │       ├── main.py         endpoints, cookies, proxy, security headers
    │       ├── oidc.py         Authlib setup (code flow with PKCE), refresh, logout URL
    │       ├── session_store.py  sessions in Postgres
    │       └── config.py       configuration
    └── spa/
        ├── package.json
        ├── vite.config.js
        ├── index.html
        └── src/
            ├── main.js
            ├── App.svelte      user interface
            ├── bff.js          all of the SPA's auth logic
            └── app.css
```

---

## Troubleshooting

**`port is already allocated`**
Another service is using port 8100 or 8180. Either stop that service or change the ports in
`docker-compose.yml`. For Keycloak, `KC_HOSTNAME`, `KC_HTTP_PORT`, all `OIDC_*` URLs and the
port mapping must be changed together. For the web port, also change `PUBLIC_URL` as well as
`redirectUris` and `post.logout.redirect.uris` in `keycloak/realm-demo.json`. After changing
the realm, run `docker compose -p bff-demo down` and start again so that Keycloak re-imports
the realm.

**Login ends with "Invalid parameter: redirect_uri"**
The BFF's redirect URI (`PUBLIC_URL` + `/bff/callback`) does not match `redirectUris` in the
realm.

**"Login failed" after the redirect back**
Usually the issuer does not match. Check the logs:
`docker compose -p bff-demo logs web`. The `issuer` in the discovery document must exactly
match the `iss` in the token, i.e. the address under which the browser reaches Keycloak
(`KC_HOSTNAME`).

**"Login expired, please try again"**
More than 10 minutes passed between clicking sign in and the redirect back, or the login
cookie is missing (e.g. because cookies are blocked).

**Login does not work right after startup**
Keycloak is still starting. Wait with `docker compose -p bff-demo logs -f keycloak` until
`Running the server in development mode` appears.

**Signed out after `docker compose down -v`**
This is expected: the volume containing the sessions was deleted.

---

## Path to Azure (Entra ID and ACA)

The architecture stays the same; only the building blocks are swapped:

| Local | Azure |
|---|---|
| Keycloak | Entra ID |
| `web` on port 8100 | container app with external ingress and HTTPS |
| `api` without a port | container app with internal ingress |
| Postgres container | Azure Database for PostgreSQL (Flexible Server) |
| client secret in `docker-compose.yml` | user-assigned managed identity with a federated identity credential |
| `TOKEN_ENCRYPTION_KEY` in `docker-compose.yml` | secret in Key Vault, read via managed identity |

Steps:

1. **App registration in Entra ID**
   - Platform "Web", redirect URI `https://<web-app>/bff/callback`, front-channel logout URL
     as needed.
   - Under "Expose an API", create the application ID URI `api://<client-id>` and the scope
     `access_as_user`. One registration is enough for both BFF and API: the BFF signs in with
     it and requests tokens for its own scope. Two separate registrations only pay off once
     other clients use the API.
2. **Configure the BFF**
   - `OIDC_METADATA_URL=https://login.microsoftonline.com/<tenant-id>/v2.0/.well-known/openid-configuration`
     (no code change needed: Authlib reads all endpoints from it).
   - `OIDC_SCOPE="openid profile email offline_access api://<client-id>/access_as_user"`
   - `COOKIE_SECURE=true`
3. **Configure the API**
   - Set `API_AUDIENCE` to the `aud` of the Entra access tokens (depending on the token
     version, the client ID or `api://<client-id>`).
   - `OIDC_JWKS_URL` from the discovery document (`jwks_uri`).
   - Optionally also check the `scp` scope claim.
4. **Without a client secret**
   Attach a user-assigned managed identity to the `web` app and register it as a federated
   identity credential on the app registration. The BFF then authenticates with a token of the
   managed identity instead of a secret. With Authlib, the managed identity token has to be
   sent as `client_assertion` (a small custom client authentication method); MSAL Python
   supports this setup out of the box.
5. **Secrets**
   Load `TOKEN_ENCRYPTION_KEY`, `LOGIN_STATE_SECRET` and the database credentials from Key Vault, ideally also
   signing in to the database via Entra ID instead of a password.

---

## Deliberate simplifications

To keep the example easy to follow, some things required in production are missing:

- **Todos in memory:** they are lost on every API restart.
- **Concurrent refresh:** two simultaneous requests with an expired token will both refresh
  it. With Keycloak this is harmless. With refresh token rotation (e.g. Entra ID for SPAs) a
  per-session lock would be needed.
- **No rate limiting** and no audit log in the BFF.
- **No back-channel logout:** if the user signs out directly at Keycloak, the BFF session
  remains until the next failed refresh.
- **No tests and no CI pipeline.**
- **Keycloak in dev mode** (`start-dev`) with an embedded database.
- **No HTTPS locally**, hence no `Secure` cookie and no `__Host-` prefix.

---

## Further reading

- [OAuth 2.0 for Browser-Based Applications (RFC 10017, BCP 212)](https://www.rfc-editor.org/rfc/rfc10017)
- [OAuth 2.0 Security Best Current Practice (RFC 9700)](https://www.rfc-editor.org/rfc/rfc9700)
- [PKCE (RFC 7636)](https://www.rfc-editor.org/rfc/rfc7636)
- [Authlib: OAuth client for Starlette/FastAPI](https://docs.authlib.org/en/latest/client/starlette.html)
- [uv: using uv in Docker](https://docs.astral.sh/uv/guides/integration/docker/)
- [ruff: rules](https://docs.astral.sh/ruff/rules/)
- [Keycloak: configuring the hostname](https://www.keycloak.org/server/hostname)
- [Azure Container Apps: ingress](https://learn.microsoft.com/azure/container-apps/ingress-overview)
