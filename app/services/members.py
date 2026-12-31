"""Project memberships: who is on a project, with which role, and the rules that keep access safe."""
import uuid

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.access import permissions_for, role_permissions
from app.core.security import CurrentUser
from app.models.user import ProjectMember, Role, User
from app.services.audit import record_audit


def add_owner(db: Session, project_id: uuid.UUID, user: CurrentUser) -> None:
    """Whoever creates a project owns it."""
    if not db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user.id)):
        db.add(ProjectMember(project_id=project_id, user_id=user.id, role_key="owner", added_by=user.username))


def _owners(db: Session, project_id: uuid.UUID) -> int:
    return db.scalar(select(func.count(ProjectMember.id)).where(ProjectMember.project_id == project_id,
                                                                ProjectMember.role_key == "owner")) or 0


def _check_grant(db: Session, actor: CurrentUser, project_id: uuid.UUID, role_key: str) -> Role:
    role = db.get(Role, role_key)
    if role is None:
        raise HTTPException(status_code=422, detail=f"Unknown role {role_key}")
    if not actor.is_admin:
        _, mine = permissions_for(db, actor, project_id)
        extra = set(role.permissions) - mine
        if extra:  # nobody hands out more than they have
            raise HTTPException(status_code=403, detail="You cannot grant a role with permissions you do not have: "
                                                        + ", ".join(sorted(extra)))
    return role


def add(db: Session, actor: CurrentUser, project_id: uuid.UUID, user: User, role_key: str) -> ProjectMember:
    if not user.is_active:
        raise HTTPException(status_code=409, detail=f"{user.username} is deactivated")
    if db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user.id)):
        raise HTTPException(status_code=409, detail=f"{user.username} is already a member; change the role instead")
    _check_grant(db, actor, project_id, role_key)
    member = ProjectMember(project_id=project_id, user_id=user.id, role_key=role_key, added_by=actor.username)
    db.add(member)
    db.flush()
    record_audit(db, actor=actor.username, action="member.added", entity_type="user", entity_id=user.id,
                 project_id=project_id, after={"user": user.username, "role": role_key})
    return member


def change(db: Session, actor: CurrentUser, member: ProjectMember, role_key: str) -> ProjectMember:
    _check_grant(db, actor, member.project_id, role_key)
    if not actor.is_admin and not (role_permissions(db, member.role_key) <= permissions_for(db, actor, member.project_id)[1]):
        raise HTTPException(status_code=403, detail="You cannot change the role of a member who has more permissions than you")
    if member.role_key == "owner" and role_key != "owner" and _owners(db, member.project_id) == 1:
        raise HTTPException(status_code=409, detail="A project needs at least one owner: make someone else owner first")
    before = member.role_key
    member.role_key = role_key
    record_audit(db, actor=actor.username, action="member.role_changed", entity_type="user", entity_id=member.user_id,
                 project_id=member.project_id, before={"role": before}, after={"role": role_key, "user": member.user.username})
    return member


def remove(db: Session, actor: CurrentUser, member: ProjectMember) -> None:
    if not actor.is_admin and member.user_id != actor.id and \
            not (role_permissions(db, member.role_key) <= permissions_for(db, actor, member.project_id)[1]):
        raise HTTPException(status_code=403, detail="You cannot remove a member who has more permissions than you")
    if member.role_key == "owner" and _owners(db, member.project_id) == 1:
        raise HTTPException(status_code=409, detail="A project needs at least one owner")
    record_audit(db, actor=actor.username, action="member.removed", entity_type="user", entity_id=member.user_id,
                 project_id=member.project_id, before={"user": member.user.username, "role": member.role_key})
    db.delete(member)


def view(db: Session, member: ProjectMember) -> dict:
    user = member.user
    return {"user_id": user.id, "username": user.username, "display_name": user.display_name, "role": member.role_key,
            "user_type": user.user_type, "is_active": user.is_active, "added_by": member.added_by,
            "added_at": member.created_at}
