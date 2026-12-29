import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

import jwt
import psycopg
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from passlib.context import CryptContext
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from db_pool import get_connection


ISSUER = "ops-copilot"
TOKEN_LIFETIME = timedelta(minutes=30)
bearer = HTTPBearer(auto_error=False)
password_context = CryptContext(schemes=["pbkdf2_sha256"], pbkdf2_sha256__rounds=600_000)


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=256)


class Principal(BaseModel):
    username: str
    role: Literal["analyst", "admin"]


@dataclass(frozen=True)
class UserRecord:
    username: str
    hashed_password: str
    role: Literal["analyst", "admin"]
    is_active: bool


def hash_password(password: str) -> str:
    return password_context.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    try:
        return password_context.verify(password, hashed_password)
    except ValueError:
        return False


DUMMY_HASH = hash_password("dummy-password-verification")


def lookup_user(username: str) -> UserRecord | None:
    try:
        with get_connection(connect_timeout=5, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT username, hashed_password, role, is_active FROM auth.users WHERE username = %s",
                (username,),
            ).fetchone()
    except psycopg.Error as error:
        raise HTTPException(status_code=503, detail="Authentication is unavailable.") from error
    return UserRecord(**row) if row else None


def signing_key() -> str:
    key = os.getenv("JWT_SECRET", "")
    if len(key.encode()) < 32:
        raise HTTPException(status_code=503, detail="Authentication is unavailable.")
    return key


def login_user(login: Login) -> str:
    user = lookup_user(login.username)
    if user is None or not user.is_active:
        verify_password(login.password, DUMMY_HASH)
        raise HTTPException(status_code=401, detail="Invalid credentials.")
    if not verify_password(login.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid credentials.")

    now = datetime.now(timezone.utc)
    claims = {"sub": user.username, "role": user.role, "iss": ISSUER, "iat": now, "exp": now + TOKEN_LIFETIME}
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

    user = lookup_user(claims["sub"])
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Invalid identity.")
    return Principal(username=user.username, role=user.role)
