"""Backend for Frontend.

Liefert die Svelte-SPA aus und ist der einzige Teil des Systems, der Tokens kennt.
Der Browser bekommt nur ein HttpOnly-Cookie mit einer Session-ID.

Endpunkte:
  GET  /bff/login     -> Weiterleitung zum Identity Provider
  GET  /bff/callback  -> Code gegen Tokens tauschen, Session anlegen, Cookie setzen
  GET  /bff/me        -> Login-Status und Nutzerdaten (ohne Tokens)
  POST /bff/logout    -> Session löschen, Logout-URL des IdP zurückgeben
  *    /api/{pfad}    -> Proxy zur internen API, mit Bearer-Token aus der Session
  *    /              -> statische Dateien der SPA
"""

import asyncio
import contextlib
import json
import logging
import os
import secrets
import time

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import oidc
from .config import load_settings
from .session_store import Session, SessionStore

log = logging.getLogger("bff")
settings = load_settings()
store = SessionStore(
    settings.database_url, settings.token_encryption_key, settings.session_lifetime_seconds
)
fernet = Fernet(settings.token_encryption_key)
jwks = jwt.PyJWKClient(settings.jwks_url, cache_keys=True)

LOGIN_TTL_SECONDS = 600
REFRESH_SKEW_SECONDS = 30
CLEANUP_INTERVAL_SECONDS = 600


async def _cleanup_loop() -> None:
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
        try:
            removed = await store.delete_expired()
            if removed:
                log.info("%s abgelaufene Sessions gelöscht", removed)
        except Exception:
            log.exception("Aufräumen der Sessions fehlgeschlagen")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    await store.open()
    app.state.http = httpx.AsyncClient(timeout=10)
    cleanup = asyncio.create_task(_cleanup_loop())
    yield
    cleanup.cancel()
    await app.state.http.aclose()
    await store.close()


app = FastAPI(title="Demo BFF", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    # Eine strenge CSP ist die wichtigste Verteidigung gegen XSS. Der BFF begrenzt nur
    # den Schaden, falls es trotzdem passiert.
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    )
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


def _set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        httponly=True,
        secure=settings.cookie_secure,
        # Lax statt Strict: Beim Rücksprung vom IdP (Navigation von einer fremden
        # Seite) muss das Login-Cookie mitgeschickt werden.
        samesite="lax",
    )


def _delete_cookie(response: Response, name: str) -> None:
    response.delete_cookie(
        name, path="/", httponly=True, secure=settings.cookie_secure, samesite="lax"
    )


def _require_csrf_header(request: Request) -> None:
    # Ein eigener Header kann von fremden Seiten nicht ohne CORS-Freigabe gesetzt
    # werden. Zusammen mit SameSite ist das der CSRF-Schutz.
    if request.headers.get("x-csrf") != "1":
        raise HTTPException(status_code=403, detail="X-CSRF-Header fehlt")


def _safe_return_url(value: str | None) -> str:
    # Nur relative Pfade erlauben, sonst wäre das ein Open Redirect.
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    return value


async def _current_session(request: Request) -> Session | None:
    session_id = request.cookies.get(settings.session_cookie)
    if not session_id:
        return None
    return await store.get(session_id)


async def _fresh_access_token(request: Request, session: Session) -> str | None:
    tokens = session.tokens
    if tokens["access_expires_at"] - REFRESH_SKEW_SECONDS > time.time():
        return tokens["access_token"]
    try:
        tokens = await oidc.refresh_tokens(request.app.state.http, settings, tokens)
    except oidc.OidcError:
        log.info("Refresh fehlgeschlagen, Session wird beendet")
        await store.delete(session.id)
        return None
    await store.update_tokens(session.id, tokens)
    return tokens["access_token"]


@app.get("/bff/login")
async def login(returnUrl: str | None = None) -> Response:
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier, challenge = oidc.new_pkce_pair()
    # Den Zwischenstand des Logins halten wir verschlüsselt in einem kurzlebigen Cookie.
    login_state = {
        "state": state,
        "nonce": nonce,
        "verifier": verifier,
        "return_url": _safe_return_url(returnUrl),
    }
    response = RedirectResponse(oidc.build_authorize_url(settings, state, nonce, challenge), 302)
    _set_cookie(
        response,
        settings.login_cookie,
        fernet.encrypt(json.dumps(login_state).encode()).decode(),
        LOGIN_TTL_SECONDS,
    )
    return response


@app.get("/bff/callback")
async def callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    if error:
        return PlainTextResponse(f"Login abgebrochen: {error}", status_code=400)
    raw = request.cookies.get(settings.login_cookie)
    if not raw or not code or not state:
        return PlainTextResponse("Ungültiger Login-Rücksprung", status_code=400)
    try:
        login_state = json.loads(fernet.decrypt(raw.encode(), ttl=LOGIN_TTL_SECONDS))
    except InvalidToken:
        return PlainTextResponse("Login abgelaufen, bitte erneut versuchen", status_code=400)
    if not secrets.compare_digest(login_state["state"], state):
        return PlainTextResponse("State stimmt nicht", status_code=400)

    try:
        tokens = await oidc.exchange_code(
            request.app.state.http, settings, code, login_state["verifier"]
        )
        claims = oidc.validate_id_token(settings, jwks, tokens["id_token"], login_state["nonce"])
    except (oidc.OidcError, jwt.PyJWTError) as exc:
        log.warning("Login fehlgeschlagen: %s", exc)
        return PlainTextResponse("Login fehlgeschlagen", status_code=400)

    user = {
        "sub": claims["sub"],
        "name": claims.get("name") or claims.get("preferred_username"),
        "email": claims.get("email"),
    }
    session_id = await store.create(user, tokens)

    response = RedirectResponse(login_state["return_url"], 302)
    _set_cookie(response, settings.session_cookie, session_id, settings.session_lifetime_seconds)
    _delete_cookie(response, settings.login_cookie)
    return response


@app.get("/bff/me")
async def me(request: Request) -> dict:
    session = await _current_session(request)
    if session is None:
        return {"authenticated": False}
    return {"authenticated": True, "user": session.user}


@app.post("/bff/logout")
async def logout(request: Request) -> Response:
    _require_csrf_header(request)
    session = await _current_session(request)
    id_token = session.tokens.get("id_token") if session else None
    if session:
        await store.delete(session.id)
    response = JSONResponse({"logoutUrl": oidc.build_logout_url(settings, id_token)})
    _delete_cookie(response, settings.session_cookie)
    return response


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def api_proxy(path: str, request: Request) -> Response:
    _require_csrf_header(request)
    session = await _current_session(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Nicht angemeldet")
    access_token = await _fresh_access_token(request, session)
    if access_token is None:
        response = JSONResponse({"detail": "Session abgelaufen"}, status_code=401)
        _delete_cookie(response, settings.session_cookie)
        return response

    headers = {"Authorization": f"Bearer {access_token}"}
    for name in ("content-type", "accept"):
        if name in request.headers:
            headers[name] = request.headers[name]

    upstream = await request.app.state.http.request(
        request.method,
        f"{settings.api_base_url}/{path}",
        params=request.query_params,
        content=await request.body(),
        headers=headers,
    )
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type"),
    )


# Muss als Letztes kommen, damit /bff und /api vorher greifen.
if os.path.isdir(settings.static_dir):
    app.mount("/", StaticFiles(directory=settings.static_dir, html=True), name="spa")
