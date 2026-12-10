import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    public_url: str
    # Discovery document. Authlib reads the issuer and all endpoints from it.
    oidc_metadata_url: str
    client_id: str
    client_secret: str
    scope: str
    api_base_url: str
    database_url: str
    token_encryption_key: str
    # Signs the short-lived login cookie (state, nonce, PKCE verifier).
    login_state_secret: str
    cookie_secure: bool
    session_lifetime_seconds: int
    static_dir: str

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_url}/bff/callback"

    # With HTTPS the __Host- prefix applies: the browser only accepts the cookie with
    # Secure, without a Domain attribute and with Path=/. Over plain http this does not
    # work in every browser.
    @property
    def session_cookie(self) -> str:
        return "__Host-bff-session" if self.cookie_secure else "bff-session"

    @property
    def login_cookie(self) -> str:
        return "__Host-bff-login" if self.cookie_secure else "bff-login"


def load_settings() -> Settings:
    env = os.environ
    return Settings(
        public_url=env["PUBLIC_URL"].rstrip("/"),
        oidc_metadata_url=env["OIDC_METADATA_URL"],
        client_id=env["OIDC_CLIENT_ID"],
        client_secret=env["OIDC_CLIENT_SECRET"],
        scope=env.get("OIDC_SCOPE", "openid profile email"),
        api_base_url=env["API_BASE_URL"].rstrip("/"),
        database_url=env["DATABASE_URL"],
        token_encryption_key=env["TOKEN_ENCRYPTION_KEY"],
        login_state_secret=env["LOGIN_STATE_SECRET"],
        cookie_secure=env.get("COOKIE_SECURE", "true").lower() == "true",
        session_lifetime_seconds=int(env.get("SESSION_LIFETIME_SECONDS", str(8 * 3600))),
        static_dir=env.get("STATIC_DIR", "/app/static"),
    )
