import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field


ISSUER = "ops-copilot"
TOKEN_LIFETIME = timedelta(minutes=30)
bearer = HTTPBearer(auto_error=False)


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=256)


class Principal(BaseModel):
    username: Literal["analyst", "admin"]
    role: Literal["analyst", "admin"]


def signing_key() -> str:
    key = os.getenv("JWT_SECRET", "")
    if len(key.encode()) < 32:
        raise HTTPException(status_code=503, detail="Authentication is unavailable.")
    return key


def login_user(login: Login) -> str:
    passwords = {"analyst": os.getenv("ANALYST_PASSWORD"), "admin": os.getenv("ADMIN_PASSWORD")}
    expected = passwords.get(login.username)
    if not expected or not secrets.compare_digest(login.password.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid credentials.")

    now = datetime.now(timezone.utc)
    claims = {"sub": login.username, "iss": ISSUER, "iat": now, "exp": now + TOKEN_LIFETIME}
    return jwt.encode(claims, signing_key(), algorithm="HS256")


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Principal:
    if credentials is None:
        raise HTTPException(status_code=401, detail="A bearer token is required.", headers={"WWW-Authenticate": "Bearer"})

    try:
        claims = jwt.decode(
            credentials.credentials,
            signing_key(),
            algorithms=["HS256"],
            issuer=ISSUER,
            options={"require": ["exp", "iat", "iss", "sub"]},
        )
    except jwt.InvalidTokenError as error:
        raise HTTPException(status_code=401, detail="Invalid or expired token.", headers={"WWW-Authenticate": "Bearer"}) from error

    username = claims["sub"]
    if username not in {"analyst", "admin"}:
        raise HTTPException(status_code=401, detail="Invalid identity.")
    return Principal(username=username, role=username)
