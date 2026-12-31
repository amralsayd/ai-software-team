"""Users (admin), roles and permissions, project members and the caller's access."""
import re
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.routes.projects import get_project_or_404
from app.core.access import permissions_for
from app.core.permissions import BUILTIN_ROLES, PERMISSIONS, ROLE_NAMES_AR
from app.core.security import CurrentUser, check_password_strength, get_current_user, hash_password
from app.db.session import get_db
from app.models.project import Project
from app.models.user import ProjectMember, Role, User
from app.services import members
from app.services.audit import record_audit

router = APIRouter()
USERNAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9._-]{1,79}$")
ROLE_KEY = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


class UserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=80)
    display_name: str = Field(min_length=1, max_length=120)
    email: str | None = Field(default=None, max_length=200)
    password: str = Field(min_length=1, max_length=200)
    user_type: Literal["admin", "member"] = "member"
    can_create_projects: bool = True


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    email: str | None = Field(default=None, max_length=200)
    user_type: Literal["admin", "member"] | None = None
    can_create_projects: bool | None = None
    is_active: bool | None = None


class PasswordReset(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class RoleBody(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=1000)
    permissions: list[str]


class RoleCreate(RoleBody):
    key: str = Field(min_length=2, max_length=40)


class MemberAdd(BaseModel):
    username: str = Field(min_length=2, max_length=80)
    role: str = Field(min_length=2, max_length=40)


class MemberChange(BaseModel):
    role: str = Field(min_length=2, max_length=40)


def _user_view(db: Session, user: User, memberships: bool = False) -> dict:
    data = {"id": user.id, "username": user.username, "display_name": user.display_name, "email": user.email,
            "user_type": user.user_type, "can_create_projects": user.can_create_projects, "is_active": user.is_active,
            "last_login_at": user.last_login_at, "created_at": user.created_at, "created_by": user.created_by,
            "projects": db.scalar(select(func.count(ProjectMember.id)).where(ProjectMember.user_id == user.id)) or 0}
    if memberships:
        rows = db.execute(select(ProjectMember, Project.name).join(Project, Project.id == ProjectMember.project_id)
                          .where(ProjectMember.user_id == user.id).order_by(Project.name)).all()
        data["memberships"] = [{"project_id": m.project_id, "project": name, "role": m.role_key} for m, name in rows]
    return data


def _user(db: Session, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


def _active_admins(db: Session) -> int:
    return db.scalar(select(func.count(User.id)).where(User.user_type == "admin", User.is_active.is_(True))) or 0


# --- users (admin) ---------------------------------------------------------------------------------------

@router.get("/users")
def list_users(db: Session = Depends(get_db)):
    return [_user_view(db, u) for u in db.scalars(select(User).order_by(User.username))]


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(payload: UserCreate, db: Session = Depends(get_db), actor: CurrentUser = Depends(get_current_user)):
    if not USERNAME.match(payload.username):
        raise HTTPException(status_code=422, detail="Username: letters, digits, dot, dash or underscore; starts with a letter")
    if db.scalar(select(User.id).where(func.lower(User.username) == payload.username.lower())):
        raise HTTPException(status_code=409, detail="This username is taken")
    check_password_strength(payload.password, payload.username)
    user = User(username=payload.username, display_name=payload.display_name, email=payload.email,
                password_hash=hash_password(payload.password), user_type=payload.user_type,
                can_create_projects=payload.can_create_projects, is_active=True, created_by=actor.username)
    db.add(user)
    db.flush()
    record_audit(db, actor=actor.username, action="user.created", entity_type="user", entity_id=user.id,
                 after={"username": user.username, "user_type": user.user_type})
    db.commit()
    return _user_view(db, user)


@router.get("/users/directory")
def user_directory(q: str = Query(default="", max_length=80), db: Session = Depends(get_db)):
    """Active users to add as project members: username and name only."""
    statement = select(User).where(User.is_active.is_(True))
    if q:
        statement = statement.where(or_(User.username.ilike(f"%{q}%"), User.display_name.ilike(f"%{q}%")))
    return [{"id": u.id, "username": u.username, "display_name": u.display_name}
            for u in db.scalars(statement.order_by(User.username).limit(50))]


@router.get("/users/{user_id}")
def get_user(user_id: uuid.UUID, db: Session = Depends(get_db)):
    return _user_view(db, _user(db, user_id), memberships=True)


@router.patch("/users/{user_id}")
def update_user(user_id: uuid.UUID, payload: UserUpdate, db: Session = Depends(get_db),
                actor: CurrentUser = Depends(get_current_user)):
    user = _user(db, user_id)
    changes = payload.model_dump(exclude_none=True)
    losing_admin = user.user_type == "admin" and user.is_active and (
        changes.get("user_type") == "member" or changes.get("is_active") is False)
    if losing_admin and _active_admins(db) == 1:
        raise HTTPException(status_code=409, detail="This is the last active admin: make another admin first")
    if user.id == actor.id and (changes.get("is_active") is False or changes.get("user_type") == "member"):
        raise HTTPException(status_code=409, detail="You cannot deactivate or demote yourself")
    before = {k: getattr(user, k) for k in changes}
    for key, value in changes.items():
        setattr(user, key, value)
    if changes.get("is_active") is False:
        user.password_changed_at = datetime.now(timezone.utc)  # signs the user out everywhere
    record_audit(db, actor=actor.username, action="user.updated", entity_type="user", entity_id=user.id,
                 before=before, after=changes)
    db.commit()
    return _user_view(db, user, memberships=True)


@router.post("/users/{user_id}/password")
def reset_password(user_id: uuid.UUID, payload: PasswordReset, db: Session = Depends(get_db),
                   actor: CurrentUser = Depends(get_current_user)):
    user = _user(db, user_id)
    check_password_strength(payload.password, user.username)
    user.password_hash, user.password_changed_at = hash_password(payload.password), datetime.now(timezone.utc)
    record_audit(db, actor=actor.username, action="user.password_reset", entity_type="user", entity_id=user.id)
    db.commit()
    return {"status": "ok"}


# --- roles and permissions -------------------------------------------------------------------------------------

def _role_view(db: Session, role: Role) -> dict:
    return {"key": role.key, "name": role.name, "name_ar": ROLE_NAMES_AR.get(role.key), "description": role.description,
            "permissions": [p for p in PERMISSIONS if p in role.permissions], "builtin": role.builtin,
            "members": db.scalar(select(func.count(ProjectMember.id)).where(ProjectMember.role_key == role.key)) or 0}


def _check_permissions(permissions: list[str]) -> list[str]:
    unknown = sorted(set(permissions) - set(PERMISSIONS))
    if unknown:
        raise HTTPException(status_code=422, detail="Unknown permissions: " + ", ".join(unknown))
    if "project.view" not in permissions:
        raise HTTPException(status_code=422, detail="Every role includes project.view")
    return [p for p in PERMISSIONS if p in permissions]


@router.get("/permissions")
def list_permissions():
    return [{"key": k, "label": en, "label_ar": ar} for k, (en, ar) in PERMISSIONS.items()]


@router.get("/roles")
def list_roles(db: Session = Depends(get_db)):
    order = {key: i for i, (key, *_rest) in enumerate(BUILTIN_ROLES)}  # owner ... viewer, then custom roles
    roles = sorted(db.scalars(select(Role)).all(), key=lambda r: (order.get(r.key, len(order)), r.created_at, r.key))
    return [_role_view(db, r) for r in roles]


@router.post("/roles", status_code=status.HTTP_201_CREATED)
def create_role(payload: RoleCreate, db: Session = Depends(get_db), actor: CurrentUser = Depends(get_current_user)):
    if not ROLE_KEY.match(payload.key) or payload.key == "admin":
        raise HTTPException(status_code=422, detail="Role key: lowercase letters, digits and underscores")
    if db.get(Role, payload.key):
        raise HTTPException(status_code=409, detail="A role with this key exists")
    role = Role(key=payload.key, name=payload.name, description=payload.description,
                permissions=_check_permissions(payload.permissions), builtin=False)
    db.add(role)
    record_audit(db, actor=actor.username, action="role.created", entity_type="role", entity_id=role.key,
                 after={"permissions": role.permissions})
    db.commit()
    return _role_view(db, role)


@router.patch("/roles/{role_key}")
def update_role(role_key: str, payload: RoleBody, db: Session = Depends(get_db), actor: CurrentUser = Depends(get_current_user)):
    role = db.get(Role, role_key)
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found")
    if role.builtin:
        raise HTTPException(status_code=409, detail="Built-in roles cannot be changed; create a custom role")
    before = list(role.permissions)
    role.name, role.description, role.permissions = payload.name, payload.description, _check_permissions(payload.permissions)
    record_audit(db, actor=actor.username, action="role.updated", entity_type="role", entity_id=role.key,
                 before={"permissions": before}, after={"permissions": role.permissions})
    db.commit()
    return _role_view(db, role)


@router.delete("/roles/{role_key}", status_code=status.HTTP_204_NO_CONTENT)
def delete_role(role_key: str, db: Session = Depends(get_db), actor: CurrentUser = Depends(get_current_user)):
    role = db.get(Role, role_key)
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found")
    if role.builtin:
        raise HTTPException(status_code=409, detail="Built-in roles cannot be deleted")
    if db.scalar(select(ProjectMember.id).where(ProjectMember.role_key == role_key)):
        raise HTTPException(status_code=409, detail="Members still have this role: change their role first")
    db.delete(role)
    record_audit(db, actor=actor.username, action="role.deleted", entity_type="role", entity_id=role_key)
    db.commit()


# --- project members and access ---------------------------------------------------------------------------------

@router.get("/projects/{project_id}/access")
def my_access(project_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """The caller's role and permissions on the project, for the UI."""
    get_project_or_404(project_id, db)
    role, granted = permissions_for(db, user, project_id)
    return {"role": role, "permissions": [p for p in PERMISSIONS if p in granted], "is_admin": user.is_admin}


@router.get("/projects/{project_id}/members")
def list_members(project_id: uuid.UUID, db: Session = Depends(get_db)):
    get_project_or_404(project_id, db)
    items = db.scalars(select(ProjectMember).join(User).where(ProjectMember.project_id == project_id)
                       .order_by(ProjectMember.created_at)).all()
    return [members.view(db, m) for m in items]


def _member(db: Session, project_id: uuid.UUID, user_id: uuid.UUID) -> ProjectMember:
    member = db.scalar(select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user_id))
    if member is None:
        raise HTTPException(status_code=404, detail="Not a member of this project")
    return member


@router.post("/projects/{project_id}/members", status_code=status.HTTP_201_CREATED)
def add_member(project_id: uuid.UUID, payload: MemberAdd, db: Session = Depends(get_db),
               actor: CurrentUser = Depends(get_current_user)):
    get_project_or_404(project_id, db)
    user = db.scalar(select(User).where(func.lower(User.username) == payload.username.lower()))
    if user is None:
        raise HTTPException(status_code=404, detail="No user with this username")
    member = members.add(db, actor, project_id, user, payload.role)
    db.commit()
    return members.view(db, member)


@router.patch("/projects/{project_id}/members/{user_id}")
def change_member(project_id: uuid.UUID, user_id: uuid.UUID, payload: MemberChange, db: Session = Depends(get_db),
                  actor: CurrentUser = Depends(get_current_user)):
    member = members.change(db, actor, _member(db, project_id, user_id), payload.role)
    db.commit()
    return members.view(db, member)


@router.delete("/projects/{project_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(project_id: uuid.UUID, user_id: uuid.UUID, db: Session = Depends(get_db),
                  actor: CurrentUser = Depends(get_current_user)):
    members.remove(db, actor, _member(db, project_id, user_id))
    db.commit()
