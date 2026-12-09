"""Session-Store in Postgres.

- Im Cookie steht nur eine zufällige Session-ID.
- In der Datenbank steht nur der SHA-256-Hash dieser ID. Wer die Datenbank liest,
  kann damit keine Session übernehmen.
- Die Tokens werden mit Fernet (AES + HMAC) verschlüsselt gespeichert.
"""

import asyncio
import hashlib
import json
import secrets
from dataclasses import dataclass

import asyncpg
from cryptography.fernet import Fernet

SCHEMA = """
CREATE TABLE IF NOT EXISTS bff_sessions (
    id_hash     TEXT PRIMARY KEY,
    user_sub    TEXT        NOT NULL,
    user_claims JSONB       NOT NULL,
    tokens      BYTEA       NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS bff_sessions_expires_at ON bff_sessions (expires_at);
"""


@dataclass
class Session:
    id: str
    user: dict
    tokens: dict


def _hash(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("ascii")).hexdigest()


class SessionStore:
    def __init__(self, database_url: str, encryption_key: str, lifetime_seconds: int):
        self._url = database_url
        self._fernet = Fernet(encryption_key)
        self._lifetime = lifetime_seconds
        self._pool: asyncpg.Pool | None = None

    async def open(self) -> None:
        for attempt in range(30):
            try:
                self._pool = await asyncpg.create_pool(self._url, min_size=1, max_size=5)
                break
            except (OSError, asyncpg.PostgresError):
                if attempt == 29:
                    raise
                await asyncio.sleep(1)
        async with self._pool.acquire() as conn:
            await conn.execute(SCHEMA)

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()

    def _encrypt(self, tokens: dict) -> bytes:
        return self._fernet.encrypt(json.dumps(tokens).encode())

    def _decrypt(self, blob: bytes) -> dict:
        return json.loads(self._fernet.decrypt(blob))

    async def create(self, user: dict, tokens: dict) -> str:
        session_id = secrets.token_urlsafe(32)
        await self._pool.execute(
            """INSERT INTO bff_sessions (id_hash, user_sub, user_claims, tokens, expires_at)
               VALUES ($1, $2, $3::jsonb, $4, now() + make_interval(secs => $5))""",
            _hash(session_id),
            user["sub"],
            json.dumps(user),
            self._encrypt(tokens),
            float(self._lifetime),
        )
        return session_id

    async def get(self, session_id: str) -> Session | None:
        row = await self._pool.fetchrow(
            """SELECT user_claims, tokens FROM bff_sessions
               WHERE id_hash = $1 AND expires_at > now()""",
            _hash(session_id),
        )
        if row is None:
            return None
        return Session(session_id, json.loads(row["user_claims"]), self._decrypt(row["tokens"]))

    async def update_tokens(self, session_id: str, tokens: dict) -> None:
        await self._pool.execute(
            "UPDATE bff_sessions SET tokens = $2 WHERE id_hash = $1",
            _hash(session_id),
            self._encrypt(tokens),
        )

    async def delete(self, session_id: str) -> None:
        await self._pool.execute("DELETE FROM bff_sessions WHERE id_hash = $1", _hash(session_id))

    async def delete_expired(self) -> int:
        result = await self._pool.execute("DELETE FROM bff_sessions WHERE expires_at <= now()")
        return int(result.split()[-1])
