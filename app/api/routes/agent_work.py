"""The test script of an agent working in a task's folder (tools/task-test.sh, app/services/agent_work.py).

Not signed in as a person: the call carries the one-time token of the agent's session, valid only while that session
runs and only for running that task's tests.
"""
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.execution import repo as repos
from app.services import agent_work

router = APIRouter()


class TestRequest(BaseModel):
    __test__ = False
    files: list[str] = Field(default_factory=list, max_length=40,
                             description="Only these test files (relative paths); empty for the task's tests")


@router.post("/agent-work/{run_id}/test")
def run_tests(run_id: uuid.UUID, payload: TestRequest, authorization: str = Header(default=""),
              db: Session = Depends(get_db)) -> dict:
    token = authorization.removeprefix("Bearer ").strip()
    try:
        return agent_work.test(db, run_id, token, payload.files)
    except repos.RepoError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
