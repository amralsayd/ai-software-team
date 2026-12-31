from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.security import (CurrentUser, authenticate, check_password_strength, create_access_token,
                               get_current_user, hash_password, to_current, verify_password)
from app.db.session import get_db
from app.models.user import User
from app.services.audit import record_audit

router = APIRouter()


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class MeResponse(BaseModel):
    id: str
    username: str
    role: str
    display_name: str
    can_create_projects: bool


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=1, max_length=200)


@router.post("/login", response_model=TokenResponse)
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = authenticate(db, form.username, form.password)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password",
                            headers={"WWW-Authenticate": "Bearer"})
    return TokenResponse(access_token=create_access_token(user))


@router.get("/me", response_model=MeResponse)
def me(user: CurrentUser = Depends(get_current_user)):
    return MeResponse(id=str(user.id), username=user.username, role=user.role, display_name=user.display_name,
                      can_create_projects=user.can_create_projects)


@router.post("/password", response_model=TokenResponse)
def change_password(payload: PasswordChange, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Change your own password. Your other sessions are signed out; this one gets a new token."""
    record = db.get(User, user.id)
    if not verify_password(payload.current_password, record.password_hash):
        raise HTTPException(status_code=403, detail="The current password is wrong")
    check_password_strength(payload.new_password, record.username)
    record.password_hash = hash_password(payload.new_password)
    record.password_changed_at = datetime.now(timezone.utc)
    record_audit(db, actor=user.username, action="user.password_changed", entity_type="user", entity_id=user.id)
    db.commit()
    db.refresh(record)
    return TokenResponse(access_token=create_access_token(to_current(record)))
