# Authentication flow, step by step

This document walks through the authentication flow of the demo in plain words, one step at a
time. Each step names the place in the code where it happens and shows the relevant snippet.
For the sequence diagrams and the overall architecture, see the [README](../README.md).

**The core idea:** the browser never sees a token. It only holds a cookie with a random
session ID. All tokens live in the BFF, encrypted in Postgres. The BFF acts on behalf of the
browser towards Keycloak and the API.

Snippets are shortened where marked with `…`. Code references name the function so they stay
valid when line numbers change.

## Contents

- [Step 0: Setup at startup: the OIDC client](#step-0-setup-at-startup-the-oidc-client)
- [Step 1: The SPA sends the browser to the BFF](#step-1-the-spa-sends-the-browser-to-the-bff)
- [Step 2: The BFF prepares the login and redirects to Keycloak](#step-2-the-bff-prepares-the-login-and-redirects-to-keycloak)
- [Step 3: Back from Keycloak: exchanging the code for tokens](#step-3-back-from-keycloak-exchanging-the-code-for-tokens)
- [Step 4: Creating the session and setting the session cookie](#step-4-creating-the-session-and-setting-the-session-cookie)
- [Step 5: The SPA asks whether you are signed in](#step-5-the-spa-asks-whether-you-are-signed-in)
- [Step 6: Calling the API through the BFF](#step-6-calling-the-api-through-the-bff)
- [Step 7: Refreshing the access token](#step-7-refreshing-the-access-token)
- [Step 8: Signing out](#step-8-signing-out)

---

## Step 0: Setup at startup: the OIDC client

At startup the BFF registers Keycloak as its identity provider under the name `idp`, in
`create_oauth()` in [`oidc.py`](../web/bff/app/oidc.py):

```python
oauth.register(
    "idp",
    client_id=s.client_id,
    client_secret=s.client_secret,
    server_metadata_url=s.oidc_metadata_url,
    client_kwargs={"scope": s.scope, "code_challenge_method": "S256", "timeout": 10},
)
```

- Through `server_metadata_url`, Authlib reads Keycloak's discovery document. That is how it
  knows every endpoint: login page, token endpoint, signing keys and logout.
- `code_challenge_method: "S256"` turns on PKCE.
- Everywhere else in the code, `oauth.idp` is this client.

---

## Step 1: The SPA sends the browser to the BFF

You click "Sign in". The SPA does nothing complicated: it simply navigates the browser to an
address of the BFF. This is `login()` in [`bff.js`](../web/spa/src/bff.js):

```js
export function login() {
  const returnUrl = window.location.pathname + window.location.search;
  window.location.href = `/bff/login?returnUrl=${encodeURIComponent(returnUrl)}`;
}
```

- **`window.location.href = ...`** is a real page navigation, not a `fetch`. The browser
  leaves the app, because it has to go to Keycloak next.
- **`returnUrl`** remembers which page you were on. You come back there after the login.
- The SPA knows neither Keycloak nor any tokens. It only knows that the login starts at
  `/bff/login`.

---

## Step 2: The BFF prepares the login and redirects to Keycloak

The BFF handles the request in `login()` in [`main.py`](../web/bff/app/main.py):

```python
@app.get("/bff/login")
async def login(request: Request, returnUrl: str | None = None) -> Response:
    request.session.clear()
    request.session["return_url"] = _safe_return_url(returnUrl)
    return await oauth.idp.authorize_redirect(request, settings.redirect_uri)
```

Line by line:

1. **`request.session.clear()`** removes any leftover login attempt.
2. **`_safe_return_url(returnUrl)`** only allows paths inside the app, such as `/todos`. An
   address like `https://evil.example` becomes `/`. Otherwise someone could build a login link
   that sends you to a foreign site afterwards (an open redirect).
3. **`authorize_redirect(...)`** is the core. Authlib generates three random values:
   - **`state`** later ensures that Keycloak's answer belongs to *this* login.
   - **`nonce`** later appears in the ID token and binds it to *this* login.
   - **PKCE verifier**: it stays secret. Keycloak only receives its hash (the *challenge*).
     During the code exchange, the BFF has to present the original.

   Authlib stores these values in `request.session`. The BFF then responds with a redirect to
   Keycloak's login page, roughly like this:

   ```
   http://localhost:8180/realms/demo/protocol/openid-connect/auth
     ?response_type=code&client_id=demo-bff
     &redirect_uri=http://localhost:8100/bff/callback
     &scope=openid profile email
     &state=…&nonce=…&code_challenge=…&code_challenge_method=S256
   ```

Where does `request.session` live? In a short-lived, signed cookie managed by Starlette's
`SessionMiddleware`, configured in [`main.py`](../web/bff/app/main.py):

```python
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.login_state_secret,  # signed, so it cannot be forged
    session_cookie=settings.login_cookie,
    max_age=LOGIN_TTL_SECONDS,               # 10 minutes
    same_site="lax",
    …
)
```

This **login cookie** is *not* the session cookie that comes later. It only lives between
`/bff/login` and `/bff/callback` and bridges the time you spend at Keycloak. It is `Lax`
instead of `Strict` because the browser has to send it along when Keycloak redirects back.
That redirect comes from another site, and a `Strict` cookie would not be sent with it.

---

## Step 3: Back from Keycloak: exchanging the code for tokens

**What happens at Keycloak:** you sign in with username and password. There is no code for
this in the BFF, and the BFF never sees the password. Keycloak then sends the browser back to
the `redirect_uri` from step 2:

```
http://localhost:8100/bff/callback?state=…&code=…
```

- **`code`** is a one-time code that is only valid for a short time. It is not a token itself,
  but it can be exchanged for tokens.
- **`state`** is the same value the BFF sent in step 2.

The browser automatically sends the login cookie along. That is exactly why it is `Lax`.

**The BFF handles the redirect** in `callback()` in [`main.py`](../web/bff/app/main.py):

```python
@app.get("/bff/callback")
async def callback(request: Request) -> Response:
    return_url = request.session.pop("return_url", "/")
    try:
        token = await oauth.idp.authorize_access_token(request)
    except MismatchingStateError:
        return PlainTextResponse("Login expired, please try again", status_code=400)
    except oidc.OIDC_ERRORS as exc:
        log.warning("Login failed: %s", exc)
        return PlainTextResponse("Login failed", status_code=400)
    finally:
        request.session.clear()
```

All the work happens in the single line **`authorize_access_token`**. Authlib does three
things in order:

1. **Compare `state`.** The value in the URL must match the one in the login cookie. If it
   does not, the cookie has expired or someone is trying to slip you a foreign login. Authlib
   raises `MismatchingStateError`, and the BFF answers "Login expired".

2. **Exchange the code.** The BFF sends a request directly from server to server to
   Keycloak, without the browser:

   ```
   POST http://keycloak:8180/realms/demo/protocol/openid-connect/token
   Authorization: Basic base64(demo-bff:demo-bff-secret)   ← client secret

   grant_type=authorization_code
   &code=…
   &redirect_uri=http://localhost:8100/bff/callback
   &code_verifier=…                                         ← PKCE original
   ```

   Keycloak checks two things:
   - **Client secret:** is this really the BFF?
   - **Verifier:** does its hash match the challenge from step 2? This proves that the code
     comes from *exactly this* login.

   A stolen code is therefore useless to an attacker: they have neither the secret nor the
   verifier.

3. **Validate the ID token.** Keycloak responds with three tokens:

   ```json
   { "access_token": "eyJ…", "refresh_token": "eyJ…", "id_token": "eyJ…",
     "expires_in": 300, "token_type": "Bearer" }
   ```

   Authlib validates the ID token: signature (with Keycloak's keys), issuer (`iss`), audience
   (`aud` = `demo-bff`), expiry (`exp`) and the `nonce` from step 2. It puts the claims about
   you into `token["userinfo"]`.

**`finally: request.session.clear()`** empties the login cookie in every case, whether the
login succeeded or not. It has done its job, and a login attempt cannot be used twice.

At this point the BFF holds the tokens, but only in the memory of this one request.

---

## Step 4: Creating the session and setting the session cookie

The BFF now turns the tokens into a persistent session stored in Postgres. The browser only
gets a number for it: the session ID.

### 4.1 Extract the user data

Still in `callback()` in [`main.py`](../web/bff/app/main.py):

```python
claims = token.get("userinfo")
if not claims:
    return PlainTextResponse("Login failed", status_code=400)
user = {
    "sub": claims["sub"],
    "name": claims.get("name") or claims.get("preferred_username"),
    "email": claims.get("email"),
}
```

From the validated ID token, the BFF keeps only three values:

- **`sub`** is the stable user ID at Keycloak.
- **`name`** and **`email`** are what the SPA needs for display.

### 4.2 Reduce the tokens to what is needed

In `session_tokens()` in [`oidc.py`](../web/bff/app/oidc.py):

```python
return {
    "access_token": token["access_token"],
    "refresh_token": token.get("refresh_token") or previous.get("refresh_token"),
    "id_token": token.get("id_token") or previous.get("id_token"),
    "access_expires_at": int(token.get("expires_at") or time.time() + 300),
}
```

The BFF keeps exactly these four values, because it needs them later:

- **`access_token`** is sent to the API.
- **`refresh_token`** is used to get a new access token.
- **`id_token`** is part of the logout.
- **`access_expires_at`** tells the BFF when to refresh.

### 4.3 Store the session in Postgres

In `SessionStore.create()` in [`session_store.py`](../web/bff/app/session_store.py):

```python
session_id = secrets.token_urlsafe(32)          # 256 bits of randomness
await self._pool.execute(
    """INSERT INTO bff_sessions (id_hash, user_sub, user_claims, tokens, expires_at)
       VALUES ($1, $2, $3::jsonb, $4, now() + make_interval(secs => $5))""",
    _hash(session_id),
    user["sub"],
    json.dumps(user),
    self._encrypt(tokens),
    float(self._lifetime),                      # 8 hours
)
return session_id
```

Two protections are built in:

- **Only the hash of the ID is stored** (`_hash()`):

  ```python
  return hashlib.sha256(session_id.encode("ascii")).hexdigest()
  ```

  Only the browser knows the real ID. Anyone reading the database sees only hashes and
  cannot build a valid cookie from them.

- **The tokens are encrypted** (`_encrypt()`):

  ```python
  return self._fernet.encrypt(json.dumps(tokens).encode())
  ```

  Fernet encrypts with AES and additionally protects the data against tampering with an HMAC.
  Without the `TOKEN_ENCRYPTION_KEY`, the tokens in the database are worthless.

### 4.4 Set the cookie and return to the app

Back in `callback()` in [`main.py`](../web/bff/app/main.py):

```python
response = RedirectResponse(return_url, 302)
_set_cookie(response, settings.session_cookie, session_id, settings.session_lifetime_seconds)
return response
```

`_set_cookie()` defines what the cookie looks like:

```python
response.set_cookie(
    name, value, max_age=max_age, path="/",
    httponly=True,                  # JavaScript cannot read it
    secure=settings.cookie_secure,  # with HTTPS: only sent over HTTPS
    samesite="strict",              # never sent with requests started by other sites
)
```

The browser receives this response:

```
HTTP/1.1 302 Found
location: /
set-cookie: bff-session=ebMh6G…; HttpOnly; Max-Age=28800; Path=/; SameSite=strict
```

With HTTPS the cookie is called `__Host-bff-session` (see `session_cookie` in
[`config.py`](../web/bff/app/config.py)). For cookies with this prefix, the browser only
accepts them with `Secure`, without `Domain` and with `Path=/`. As a result, no subdomain can
plant such a cookie either.

The browser follows the redirect and loads the app again, this time with the session cookie.

---

## Step 5: The SPA asks whether you are signed in

The browser now has the session cookie and reloads the app. But the SPA knows nothing about
your login yet. It cannot read the cookie, because it is `HttpOnly`. So it asks the BFF.

### 5.1 The SPA asks on startup

In `onMount` in [`App.svelte`](../web/spa/src/App.svelte):

```js
onMount(async () => {
  await run(async () => {
    user = await fetchMe();
    if (user) todos = await api('/todos');
  });
  loading = false;
});
```

`fetchMe()` in [`bff.js`](../web/spa/src/bff.js):

```js
const res = await fetch('/bff/me');
const data = await res.json();
return data.authenticated ? data.user : null;
```

The SPA never sets the cookie itself. The browser attaches it automatically, because the
request goes to the same origin the page came from. `SameSite=strict` is no problem here
either: what counts is which site the request starts from, and that is the app itself. That
you just came back from Keycloak does not matter.

### 5.2 The BFF looks up the session

In `me()` in [`main.py`](../web/bff/app/main.py):

```python
@app.get("/bff/me")
async def me(request: Request) -> dict:
    session = await _current_session(request)
    if session is None:
        return {"authenticated": False}
    return {"authenticated": True, "user": session.user}
```

`_current_session()` takes the ID from the cookie:

```python
session_id = request.cookies.get(settings.session_cookie)
if not session_id:
    return None
return await store.get(session_id)
```

`SessionStore.get()` in [`session_store.py`](../web/bff/app/session_store.py) looks up the
session in Postgres:

```python
row = await self._pool.fetchrow(
    """SELECT user_claims, tokens FROM bff_sessions
       WHERE id_hash = $1 AND expires_at > now()""",
    _hash(session_id),
)
if row is None:
    return None
return Session(session_id, json.loads(row["user_claims"]), self._decrypt(row["tokens"]))
```

- The BFF hashes the ID from the cookie again and searches with the hash, just as it stored
  the session in step 4.
- **`expires_at > now()`** ensures that an expired session is no longer found, even if it is
  still in the table. The background job `_cleanup_loop()` in
  [`main.py`](../web/bff/app/main.py) removes it later.

### 5.3 The answer to the SPA

```json
{ "authenticated": true,
  "user": { "sub": "…", "name": "Alice Demo", "email": "alice@example.com" } }
```

The SPA only gets name and email, no tokens. With that it shows "Signed in as Alice Demo".

From here on, the login is complete.

---

## Step 6: Calling the API through the BFF

In the last line of `onMount`, the SPA already calls `api('/todos')`. This is how an API call
travels through the BFF.

### 6.1 The SPA calls the BFF, not the API

`api()` in [`bff.js`](../web/spa/src/bff.js):

```js
const res = await fetch(`/api${path}`, {
  ...options,
  headers: {
    'X-CSRF': '1',
    'Content-Type': 'application/json',
    ...(options.headers ?? {}),
  },
});
if (res.status === 401) throw new ApiError(401, 'Not signed in (anymore)');
```

- The request goes to `/api/todos` on the BFF's own origin. The browser attaches the session
  cookie automatically.
- **`X-CSRF: 1`** is the CSRF protection (see 6.2).
- There is no `Authorization` header and no token anywhere in the SPA.

### 6.2 The BFF checks the CSRF header and the session

In `api_proxy()` in [`main.py`](../web/bff/app/main.py):

```python
@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def api_proxy(path: str, request: Request) -> Response:
    _require_csrf_header(request)
    session = await _current_session(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Not signed in")
    access_token = await _fresh_access_token(session)
    …
```

`_require_csrf_header()`:

```python
if request.headers.get("x-csrf") != "1":
    raise HTTPException(status_code=403, detail="Missing X-CSRF header")
```

A foreign site cannot send a custom header like `X-CSRF` to the BFF without a CORS grant, and
the BFF grants none. Together with `SameSite=strict`, this means that only the app itself can
trigger API calls with your session.

`_fresh_access_token()` returns a valid access token. If the current one is about to expire,
it refreshes it first (see [step 7](#step-7-refreshing-the-access-token)).

### 6.3 The BFF forwards the request with the token

Further down in `api_proxy()`:

```python
headers = {"Authorization": f"Bearer {access_token}"}
for name in ("content-type", "accept"):
    if name in request.headers:
        headers[name] = request.headers[name]

try:
    upstream = await request.app.state.http.request(
        request.method,
        f"{settings.api_base_url}/{path}",
        params=request.query_params,
        content=await request.body(),
        headers=headers,
    )
except httpx2.HTTPError as exc:
    log.warning("API request failed: %r", exc)
    raise HTTPException(status_code=502, detail="API unavailable") from exc
```

- Only here does the access token appear in a request, and only between BFF and API, inside
  the internal network.
- Only `content-type` and `accept` are copied from the browser's request. Cookies and the
  `X-CSRF` header stay in the BFF.
- If the API cannot be reached, the BFF responds with `502`.

### 6.4 The API validates the token itself

The API does not trust the BFF blindly. In `current_user()` in
[`api/main.py`](../api/main.py), it validates every token:

```python
signing_key = jwks_client.get_signing_key_from_jwt(creds.credentials)
return jwt.decode(
    creds.credentials,
    signing_key.key,
    algorithms=["RS256"],
    audience=AUDIENCE,
    issuer=ISSUER,
    options={"require": ["exp", "iat", "iss", "aud"]},
)
```

- **Signature:** checked with Keycloak's public keys (JWKS).
- **`aud` = `demo-api`:** the token was issued for this API.
- **`iss`:** the token comes from the expected Keycloak realm.
- **`exp`:** the token has not expired.

The API uses `sub` from the token to find your todos. Its response goes back through the BFF
to the SPA unchanged.

---

## Step 7: Refreshing the access token

The access token is only valid for 5 minutes. The BFF renews it on its own, and the SPA
never notices.

In `_fresh_access_token()` in [`main.py`](../web/bff/app/main.py):

```python
tokens = session.tokens
if tokens["access_expires_at"] - REFRESH_SKEW_SECONDS > time.time():
    return tokens["access_token"]
try:
    tokens = await oidc.refresh_tokens(oauth, tokens)
except oidc.IDP_REJECTED as exc:
    log.info("Token refresh rejected, ending session: %s", exc)
    await store.delete(session.id)
    return None
except oidc.IDP_UNAVAILABLE as exc:
    # Keep the session: an IdP outage must not sign out every user.
    log.warning("Token refresh failed, IdP unavailable: %r", exc)
    raise HTTPException(status_code=503, detail="Identity provider unavailable") from exc
await store.update_tokens(session.id, tokens)
return tokens["access_token"]
```

- **Still valid for more than 30 seconds** (`REFRESH_SKEW_SECONDS`): the stored token is used
  as is.
- **Otherwise** the BFF calls `refresh_tokens()` in [`oidc.py`](../web/bff/app/oidc.py):

  ```python
  fresh = await oauth.idp.fetch_access_token(
      grant_type="refresh_token", refresh_token=tokens["refresh_token"]
  )
  return session_tokens(fresh, previous=tokens)
  ```

  This is again a direct server-to-server request to Keycloak's token endpoint, with the
  client secret. `session_tokens(…, previous=tokens)` keeps the old refresh and ID token if
  Keycloak does not send new ones.

There are three possible outcomes:

| Outcome | What the BFF does | What the SPA sees |
|---|---|---|
| New tokens | stores them encrypted (`update_tokens()`) and continues | the normal API response |
| Keycloak rejects the refresh token (`IDP_REJECTED`, e.g. the Keycloak session expired) | deletes the session and the cookie | `401`, then shows "Sign in" again |
| Keycloak unreachable or server error (`IDP_UNAVAILABLE`) | keeps the session | `503`; the next attempt works again once Keycloak is back |

---

## Step 8: Signing out

### 8.1 The SPA asks the BFF to sign out

`logout()` in [`bff.js`](../web/spa/src/bff.js):

```js
const res = await fetch('/bff/logout', { method: 'POST', headers: { 'X-CSRF': '1' } });
const { logoutUrl } = await res.json();
window.location.href = logoutUrl;
```

Logout is a `POST` with the `X-CSRF` header, so a foreign site cannot sign you out.

### 8.2 The BFF ends its session

In `logout()` in [`main.py`](../web/bff/app/main.py):

```python
_require_csrf_header(request)
session = await _current_session(request)
id_token = session.tokens.get("id_token") if session else None
if session:
    await store.delete(session.id)
response = JSONResponse({"logoutUrl": await oidc.logout_url(oauth, settings, id_token)})
_delete_cookie(response, settings.session_cookie)
return response
```

- The session is deleted in Postgres, together with all tokens.
- The session cookie is cleared.
- The BFF builds Keycloak's logout URL in `logout_url()` in
  [`oidc.py`](../web/bff/app/oidc.py):

  ```python
  result = await oauth.idp.create_logout_url(
      post_logout_redirect_uri=f"{s.public_url}/",
      id_token_hint=id_token,
      client_id=s.client_id,
  )
  ```

  `id_token_hint` tells Keycloak which session to end. This is why the BFF kept the ID token
  in step 4.

### 8.3 Keycloak ends its own session

The SPA navigates to the logout URL. Keycloak ends its own session and redirects the browser
back to `http://localhost:8100/`. Without this step, the next click on "Sign in" would log
you in again without asking for a password, because Keycloak would still remember you.
