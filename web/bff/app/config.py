import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    public_url: str
    oidc_issuer: str
    # Endpoints the browser calls (login page, logout).
    oidc_public_base: str
    # Endpoints only the BFF calls server-side (token, JWKS).
    oidc_internal_base: str
    client_id: str
    client_secret: str
    scope: str
    api_base_url: str
    database_url: str
    token_encryption_key: str
    cookie_secure: bool
    session_lifetime_seconds: int
    static_dir: str

    # Keycloak paths. With Entra ID you would read these from the discovery document
    # (https://login.microsoftonline.com/<tenant>/v2.0/.well-known/openid-configuration).
    @property
    def authorize_url(self) -> str:
        return f"{self.oidc_public_base}/protocol/openid-connect/auth"

    @property
    def end_session_url(self) -> str:
        return f"{self.oidc_public_base}/protocol/openid-connect/logout"

    @property
    def token_url(self) -> str:
        return f"{self.oidc_internal_base}/protocol/openid-connect/token"

    @property
    def jwks_url(self) -> str:
        return f"{self.oidc_internal_base}/protocol/openid-connect/certs"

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
        oidc_issuer=env["OIDC_ISSUER"],
        oidc_public_base=env["OIDC_PUBLIC_BASE"].rstrip("/"),
        oidc_internal_base=env["OIDC_INTERNAL_BASE"].rstrip("/"),
        client_id=env["OIDC_CLIENT_ID"],
        client_secret=env["OIDC_CLIENT_SECRET"],
        scope=env.get("OIDC_SCOPE", "openid profile email"),
        api_base_url=env["API_BASE_URL"].rstrip("/"),
        database_url=env["DATABASE_URL"],
        token_encryption_key=env["TOKEN_ENCRYPTION_KEY"],
        cookie_secure=env.get("COOKIE_SECURE", "true").lower() == "true",
        session_lifetime_seconds=int(env.get("SESSION_LIFETIME_SECONDS", str(8 * 3600))),
        static_dir=env.get("STATIC_DIR", "/app/static"),
    )
