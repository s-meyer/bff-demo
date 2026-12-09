"""Demo-API (Resource Server).

Die API macht selbst keinen Login. Sie prüft nur bei jedem Request das Bearer-Token:
Signatur (JWKS), Issuer, Audience und Ablaufzeit. Sie ist in ACA nur intern erreichbar
und vertraut trotzdem niemandem blind (Zero Trust).
"""

import os
from typing import Annotated

import jwt
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

ISSUER = os.environ["OIDC_ISSUER"]
JWKS_URL = os.environ["OIDC_JWKS_URL"]
AUDIENCE = os.environ["API_AUDIENCE"]

jwks_client = jwt.PyJWKClient(JWKS_URL, cache_keys=True)
bearer = HTTPBearer(auto_error=False)

app = FastAPI(title="Demo API")


def current_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> dict:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Ungültiges oder fehlendes Token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if creds is None:
        raise unauthorized
    try:
        signing_key = jwks_client.get_signing_key_from_jwt(creds.credentials)
        return jwt.decode(
            creds.credentials,
            signing_key.key,
            algorithms=["RS256"],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "iss", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise unauthorized from exc


User = Annotated[dict, Depends(current_user)]

# Absichtlich simpel: Todos pro Nutzer im Arbeitsspeicher.
_todos: dict[str, list[dict]] = {}


class NewTodo(BaseModel):
    title: str


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/me")
def me(user: User) -> dict:
    """Zeigt, welche Claims die API aus dem Token sieht (nur zur Demonstration)."""
    keys = ["sub", "preferred_username", "email", "iss", "aud", "azp", "exp", "iat"]
    return {k: user.get(k) for k in keys}


@app.get("/todos")
def list_todos(user: User) -> list[dict]:
    return _todos.get(user["sub"], [])


@app.post("/todos", status_code=status.HTTP_201_CREATED)
def add_todo(todo: NewTodo, user: User) -> dict:
    items = _todos.setdefault(user["sub"], [])
    item = {"id": len(items) + 1, "title": todo.title.strip()[:200]}
    items.append(item)
    return item
