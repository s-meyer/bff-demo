"""OpenID Connect: authorization code flow with PKCE as a confidential client, via Authlib.

Authlib takes care of the security-critical protocol details:
  - discovery (endpoints and issuer from /.well-known/openid-configuration)
  - state, nonce and the PKCE code verifier/challenge (S256)
  - code exchange and ID token validation (signature via JWKS, iss, aud, exp, nonce)
  - token refresh and the RP-initiated logout URL

The session store, cookies, CSRF check and API proxy stay in the BFF itself.
"""

import time

import httpx2
from authlib.common.errors import AuthlibBaseError
from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.integrations.starlette_client import OAuth

from .config import Settings

# Errors that mean "the IdP rejected the request or was unreachable".
OIDC_ERRORS = (AuthlibBaseError, httpx2.HTTPError)


def create_oauth(s: Settings) -> OAuth:
    oauth = OAuth()
    oauth.register(
        "idp",
        client_id=s.client_id,
        # Client authentication with a secret (local). In Azure: a certificate or a
        # managed identity via a federated identity credential.
        client_secret=s.client_secret,
        server_metadata_url=s.oidc_metadata_url,
        client_kwargs={"scope": s.scope, "code_challenge_method": "S256", "timeout": 10},
    )
    return oauth


def session_tokens(token: dict, previous: dict | None = None) -> dict:
    """Reduce an Authlib token response to what the session store keeps."""
    previous = previous or {}
    return {
        "access_token": token["access_token"],
        # Some IdPs do not return a new refresh or ID token on refresh.
        "refresh_token": token.get("refresh_token") or previous.get("refresh_token"),
        "id_token": token.get("id_token") or previous.get("id_token"),
        "access_expires_at": int(token.get("expires_at") or time.time() + 300),
    }


async def refresh_tokens(oauth: OAuth, s: Settings, tokens: dict) -> dict:
    if not tokens.get("refresh_token"):
        raise AuthlibBaseError(description="No refresh token available")
    metadata = await oauth.idp.load_server_metadata()
    async with AsyncOAuth2Client(s.client_id, s.client_secret, timeout=10) as client:
        fresh = await client.refresh_token(
            metadata["token_endpoint"], refresh_token=tokens["refresh_token"]
        )
    return session_tokens(fresh, previous=tokens)


async def logout_url(oauth: OAuth, s: Settings, id_token: str | None) -> str:
    result = await oauth.idp.create_logout_url(
        post_logout_redirect_uri=f"{s.public_url}/",
        id_token_hint=id_token,
        client_id=s.client_id,
    )
    return result["url"]
