"""Backend for Frontend.

Serves the Svelte SPA and is the only part of the system that knows any tokens.
The browser only receives an HttpOnly cookie containing a session ID.

Endpoints:
  GET  /bff/login     -> redirect to the identity provider
  GET  /bff/callback  -> exchange code for tokens, create session, set cookie
  GET  /bff/me        -> login status and user data (no tokens)
  POST /bff/logout    -> delete session, return the IdP logout URL
  *    /api/{path}    -> proxy to the internal API, with the bearer token from the session
  *    /              -> static SPA files
"""

import asyncio
import contextlib
import logging
import os
import time

import httpx2
from authlib.integrations.base_client import MismatchingStateError
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import oidc
from .config import load_settings
from .session_store import Session, SessionStore

log = logging.getLogger("bff")
settings = load_settings()
store = SessionStore(
    settings.database_url, settings.token_encryption_key, settings.session_lifetime_seconds
)
oauth = oidc.create_oauth(settings)

LOGIN_TTL_SECONDS = 600
REFRESH_SKEW_SECONDS = 30
CLEANUP_INTERVAL_SECONDS = 600


async def _cleanup_loop() -> None:
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
        try:
            removed = await store.delete_expired()
            if removed:
                log.info("Deleted %s expired sessions", removed)
        except Exception:
            log.exception("Session cleanup failed")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    await store.open()
    app.state.http = httpx2.AsyncClient(timeout=10)
    cleanup = asyncio.create_task(_cleanup_loop())
    yield
    cleanup.cancel()
    await app.state.http.aclose()
    await store.close()


app = FastAPI(title="Demo BFF", lifespan=lifespan, docs_url=None, redoc_url=None)

# Authlib keeps the in-progress login (state, nonce, PKCE verifier) in request.session.
# Starlette stores it in a signed, short-lived HttpOnly cookie that exists only between
# /bff/login and /bff/callback. Signed means tamper-proof, not encrypted: the browser
# could decode it, but scripts cannot read it and it is useless without the code.
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.login_state_secret,
    session_cookie=settings.login_cookie,
    max_age=LOGIN_TTL_SECONDS,
    path="/",
    # Lax instead of Strict: the cookie must be sent when the IdP redirects back
    # (a navigation coming from another site).
    same_site="lax",
    https_only=settings.cookie_secure,
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    # A strict CSP is the primary defense against XSS. The BFF only limits the damage
    # if XSS happens anyway.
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
        # Strict, as RFC 10017 recommends: the session cookie is only needed for fetch
        # calls from the SPA itself, which are same-site even right after the IdP
        # redirect. Only the login cookie has to be Lax (see SessionMiddleware above).
        samesite="strict",
    )


def _delete_cookie(response: Response, name: str) -> None:
    response.delete_cookie(
        name, path="/", httponly=True, secure=settings.cookie_secure, samesite="strict"
    )


def _require_csrf_header(request: Request) -> None:
    # Other sites cannot set a custom header without a CORS grant. Together with
    # SameSite this is the CSRF protection.
    if request.headers.get("x-csrf") != "1":
        raise HTTPException(status_code=403, detail="Missing X-CSRF header")


def _safe_return_url(value: str | None) -> str:
    # Only allow relative paths, otherwise this would be an open redirect.
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    return value


async def _current_session(request: Request) -> Session | None:
    session_id = request.cookies.get(settings.session_cookie)
    if not session_id:
        return None
    return await store.get(session_id)


async def _fresh_access_token(session: Session) -> str | None:
    """Return a valid access token, or None if the session can no longer be used."""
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


@app.get("/bff/login")
async def login(request: Request, returnUrl: str | None = None) -> Response:
    # Authlib generates state, nonce and the PKCE pair and stores them in request.session.
    request.session.clear()
    request.session["return_url"] = _safe_return_url(returnUrl)
    return await oauth.idp.authorize_redirect(request, settings.redirect_uri)


@app.get("/bff/callback")
async def callback(request: Request) -> Response:
    return_url = request.session.pop("return_url", "/")
    try:
        # Checks state, exchanges the code (with client secret and PKCE verifier) and
        # validates the ID token (signature, iss, aud, exp, nonce).
        token = await oauth.idp.authorize_access_token(request)
    except MismatchingStateError:
        return PlainTextResponse("Login expired, please try again", status_code=400)
    except oidc.OIDC_ERRORS as exc:
        log.warning("Login failed: %s", exc)
        return PlainTextResponse("Login failed", status_code=400)
    finally:
        request.session.clear()

    claims = token.get("userinfo")
    if not claims:
        return PlainTextResponse("Login failed", status_code=400)
    user = {
        "sub": claims["sub"],
        "name": claims.get("name") or claims.get("preferred_username"),
        "email": claims.get("email"),
    }
    session_id = await store.create(user, oidc.session_tokens(token))

    response = RedirectResponse(return_url, 302)
    _set_cookie(response, settings.session_cookie, session_id, settings.session_lifetime_seconds)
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
    response = JSONResponse({"logoutUrl": await oidc.logout_url(oauth, settings, id_token)})
    _delete_cookie(response, settings.session_cookie)
    return response


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def api_proxy(path: str, request: Request) -> Response:
    _require_csrf_header(request)
    session = await _current_session(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Not signed in")
    access_token = await _fresh_access_token(session)
    if access_token is None:
        response = JSONResponse({"detail": "Session expired"}, status_code=401)
        _delete_cookie(response, settings.session_cookie)
        return response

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
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type"),
    )


# Must come last so that /bff and /api are matched first.
if os.path.isdir(settings.static_dir):
    app.mount("/", StaticFiles(directory=settings.static_dir, html=True), name="spa")
