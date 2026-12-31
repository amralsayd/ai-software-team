"""Authentication: users in the database, scrypt password hashes, JWT access tokens.

The first admin is created from ADMIN_USERNAME / ADMIN_PASSWORD when there are no users yet. A token stops working
when its user is deactivated or changes password (tokens issued before the change are rejected).
"""
import base64
import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models.user import User

ALGORITHM = "HS256"
MIN_PASSWORD = 10
oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.api_v1_prefix}/auth/login", auto_error=False)
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
_DUMMY_HASH: str | None = None


@dataclass(frozen=True)
class CurrentUser:
    id: uuid.UUID
    username: str
    role: str  # the user type: admin | member
    display_name: str = ""
    can_create_projects: bool = False
    password_stamp: str = ""  # changes with the password or on deactivation: older tokens stop working

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def validate_security_settings() -> None:
    problems = []
    if not settings.jwt_secret or len(settings.jwt_secret) < 32:
        problems.append("JWT_SECRET must be set to at least 32 characters")
    if not settings.admin_password or len(settings.admin_password) < 12:
        problems.append("ADMIN_PASSWORD must be set to at least 12 characters")
    if problems:
        raise RuntimeError("Insecure configuration: " + "; ".join(problems))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return "scrypt${n}${r}${p}${salt}${digest}".format(**_SCRYPT, salt=base64.b64encode(salt).decode(),
                                                      digest=base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        candidate = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), dklen=32, n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(candidate, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


def check_password_strength(password: str, username: str = "") -> None:
    if len(password) < MIN_PASSWORD:
        raise HTTPException(status_code=422, detail=f"The password needs at least {MIN_PASSWORD} characters")
    if username and username.lower() in password.lower():
        raise HTTPException(status_code=422, detail="The password must not contain the username")


def ensure_bootstrap_admin(db: Session) -> None:
    """The first admin, from the environment, when the users table is empty."""
    if db.scalar(select(func.count(User.id))):
        return
    db.add(User(username=settings.admin_username, display_name=settings.admin_username.capitalize(),
                password_hash=hash_password(settings.admin_password or secrets.token_urlsafe(32)), user_type="admin",
                can_create_projects=True, is_active=True, created_by="bootstrap"))
    db.commit()


def to_current(user: User) -> CurrentUser:
    return CurrentUser(id=user.id, username=user.username, role=user.user_type, display_name=user.display_name,
                       can_create_projects=user.can_create_projects or user.user_type == "admin",
                       password_stamp=user.password_changed_at.isoformat())


def authenticate(db: Session, username: str, password: str) -> CurrentUser | None:
    global _DUMMY_HASH
    ensure_bootstrap_admin(db)
    user = db.scalar(select(User).where(func.lower(User.username) == username.strip().lower()))
    if user is None or not user.is_active:
        _DUMMY_HASH = _DUMMY_HASH or hash_password("dummy-password")
        verify_password(password, _DUMMY_HASH)  # same work either way: no user enumeration by timing
        return None
    if not verify_password(password, user.password_hash):
        return None
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)
    return to_current(user)


def create_access_token(user: CurrentUser) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user.id), "username": user.username, "role": user.role, "pwd": user.password_stamp, "iat": now,
               "exp": now + timedelta(minutes=settings.access_token_expire_minutes)}
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def get_current_user(token: str | None = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> CurrentUser:
    unauthorized = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated",
                                 headers={"WWW-Authenticate": "Bearer"})
    if not token:
        raise unauthorized
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[ALGORITHM], options={"require": ["exp", "sub", "iat"]})
        user = db.get(User, uuid.UUID(payload["sub"]))
    except (jwt.PyJWTError, ValueError):
        raise unauthorized
    if user is None or not user.is_active or payload.get("pwd") != user.password_changed_at.isoformat():
        raise unauthorized
    return to_current(user)
