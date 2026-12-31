import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.models.credential import RepositoryCredential
from app.schemas.project import CredentialCreate, CredentialRead
from app.services.audit import record_audit
from app.services.credentials import encrypt_token

router = APIRouter()


@router.post("", response_model=CredentialRead, status_code=status.HTTP_201_CREATED)
def create_credential(payload: CredentialCreate, db: Session = Depends(get_db),
                      user: CurrentUser = Depends(get_current_user)):
    token = payload.token.strip()
    credential = RepositoryCredential(name=payload.name, host=payload.host, token_encrypted=encrypt_token(token),
                                      token_hint=f"…{token[-4:]}", created_by=user.username)
    db.add(credential)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="A credential with this name already exists") from exc
    record_audit(db, actor=user.username, action="credential.created", entity_type="credential",
                 entity_id=credential.id, project_id=None,
                 after={"name": credential.name, "host": credential.host, "token_hint": credential.token_hint})
    db.commit()
    db.refresh(credential)
    return credential


@router.get("", response_model=list[CredentialRead])
def list_credentials(db: Session = Depends(get_db)):
    return db.scalars(select(RepositoryCredential).order_by(RepositoryCredential.name)).all()


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_credential(credential_id: uuid.UUID, db: Session = Depends(get_db),
                      user: CurrentUser = Depends(get_current_user)):
    credential = db.get(RepositoryCredential, credential_id)
    if credential is None:
        raise HTTPException(status_code=404, detail="Credential not found")
    record_audit(db, actor=user.username, action="credential.deleted", entity_type="credential",
                 entity_id=credential.id, project_id=None,
                 before={"name": credential.name, "host": credential.host, "token_hint": credential.token_hint})
    db.delete(credential)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
