import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    public_url: str
    oidc_issuer: str
    # Endpunkte, die der Browser aufruft (Login-Seite, Logout).
    oidc_public_base: str
    # Endpunkte, die nur der BFF serverseitig aufruft (Token, JWKS).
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

    # Keycloak-Pfade. Bei Entra ID würde man diese aus dem Discovery-Dokument lesen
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

    # Mit HTTPS gilt das __Host--Präfix: Der Browser akzeptiert das Cookie nur mit
    # Secure, ohne Domain-Attribut und mit Path=/. Lokal über http geht das nicht überall.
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
