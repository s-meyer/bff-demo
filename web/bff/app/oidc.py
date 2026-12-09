"""OpenID Connect: Authorization Code Flow mit PKCE als Confidential Client.

Bewusst ohne Auth-Framework geschrieben, damit jeder Schritt sichtbar ist.
Für Entra ID würde man hier typischerweise MSAL Python verwenden.
"""

import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode

import httpx
import jwt

from .config import Settings


class OidcError(Exception):
    pass


def new_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorize_url(s: Settings, state: str, nonce: str, code_challenge: str) -> str:
    params = {
        "response_type": "code",
        "client_id": s.client_id,
        "redirect_uri": s.redirect_uri,
        "scope": s.scope,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{s.authorize_url}?{urlencode(params)}"


def build_logout_url(s: Settings, id_token: str | None) -> str:
    params = {"client_id": s.client_id, "post_logout_redirect_uri": f"{s.public_url}/"}
    if id_token:
        params["id_token_hint"] = id_token
    return f"{s.end_session_url}?{urlencode(params)}"


async def _token_request(http: httpx.AsyncClient, s: Settings, data: dict) -> dict:
    # Client-Authentifizierung mit Secret (lokal). In Azure: Zertifikat oder
    # Managed Identity über eine Federated Identity Credential.
    resp = await http.post(s.token_url, data=data, auth=(s.client_id, s.client_secret))
    if resp.status_code != 200:
        raise OidcError(f"Token-Endpunkt antwortet {resp.status_code}: {resp.text[:200]}")
    body = resp.json()
    return {
        "access_token": body["access_token"],
        "refresh_token": body.get("refresh_token"),
        "id_token": body.get("id_token"),
        "access_expires_at": int(time.time()) + int(body.get("expires_in", 300)),
    }


async def exchange_code(http: httpx.AsyncClient, s: Settings, code: str, verifier: str) -> dict:
    return await _token_request(
        http,
        s,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": s.redirect_uri,
            "code_verifier": verifier,
        },
    )


async def refresh_tokens(http: httpx.AsyncClient, s: Settings, tokens: dict) -> dict:
    if not tokens.get("refresh_token"):
        raise OidcError("Kein Refresh Token vorhanden")
    fresh = await _token_request(
        http, s, {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}
    )
    # Manche IdPs liefern beim Refresh kein neues Refresh- oder ID-Token.
    fresh["refresh_token"] = fresh["refresh_token"] or tokens["refresh_token"]
    fresh["id_token"] = fresh["id_token"] or tokens.get("id_token")
    return fresh


def validate_id_token(s: Settings, jwks: jwt.PyJWKClient, id_token: str, nonce: str) -> dict:
    key = jwks.get_signing_key_from_jwt(id_token)
    claims = jwt.decode(
        id_token,
        key.key,
        algorithms=["RS256"],
        audience=s.client_id,
        issuer=s.oidc_issuer,
        options={"require": ["exp", "iat", "sub"]},
    )
    if not secrets.compare_digest(claims.get("nonce", ""), nonce):
        raise OidcError("Nonce stimmt nicht")
    return claims
