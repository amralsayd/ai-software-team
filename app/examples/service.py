"""Builds an example project end to end: brief -> idea analysis -> approval -> analysis of one requirement.

Agent answers come from the example's handwritten content through the "example" provider (labelled simulated);
the workflow, validation, linking and reports are the real ones.
"""
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.examples import arabic_leave_portal
from app.llm.base import LLMResult
from app.llm.catalog import ModelChoice, ModelSelection
from app.models.project import Project, Requirement
from app.models.workflow import Approval, WorkflowRun
from app.services import analysis, inception, skills as skill_service

logger = logging.getLogger(__name__)
EXAMPLES = {"arabic-leave-portal": arabic_leave_portal}
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="example")
OUTPUT_KEYS = {"IdeaAnalysisOutput": "IDEA_ANALYST", "MarketResearchOutput": "MARKET_RESEARCHER",
               "ProductStrategyOutput": "PRODUCT_STRATEGIST",
               "JourneyOutput": "EXPERIENCE_DESIGNER", "ProductOwnerOutput": "PRODUCT_OWNER",
               "BusinessAnalystOutput": "BUSINESS_ANALYST", "UxDesignerOutput": "UX_DESIGNER",
               "SolutionArchitectOutput": "SOLUTION_ARCHITECT", "QaOutput": "QA_TESTER", "ScrumMasterOutput": "SCRUM_MASTER"}


class ExampleProvider:
    """Answers with an example's handwritten outputs. Labelled simulated: no model is called."""
    name = "simulation"
    effort = None

    def __init__(self, example: str, model: str):
        self.content = EXAMPLES[example]
        self.model = model

    def generate(self, *, system, user, output_type, images=None, web_search=False) -> LLMResult:
        data = getattr(self.content, OUTPUT_KEYS[output_type.__name__])
        output = output_type.model_validate(data)
        raw = output.model_dump_json()
        return LLMResult(output=output, provider=self.name, model=self.model, raw_text=raw,
                         input_tokens=(len(system) + len(user)) // 4, output_tokens=len(raw) // 4)


def _wait(run_id: uuid.UUID, timeout: float = 60) -> WorkflowRun:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with SessionLocal() as db:
            run = db.get(WorkflowRun, run_id)
            if run.status not in ("queued", "running"):
                return run
        time.sleep(0.2)
    raise TimeoutError(f"Example run {run_id} did not finish")


def create(db: Session, example: str, actor: str) -> Project:
    if example not in EXAMPLES:
        raise HTTPException(status_code=404, detail=f"Unknown example. Available: {sorted(EXAMPLES)}")
    content = EXAMPLES[example].PROJECT
    if db.scalar(select(Project).where(Project.name == content["name"])):
        raise HTTPException(status_code=409, detail=f"The example project «{content['name']}» already exists")
    project = Project(name=content["name"], description=content["description"], brief=content["brief"],
                      links=content["links"], language=content["language"], inception_status="not_started",
                      source_metadata={"example": example})
    db.add(project)
    db.flush()
    skill_service.ensure_project_skills(db, project.id)
    db.commit()
    db.refresh(project)
    _executor.submit(_build, project.id, example, actor)
    return project


def _build(project_id: uuid.UUID, example: str, actor: str) -> None:
    models = ModelSelection(default=ModelChoice(provider="example", model=f"{example}|claude-opus-5-5"))
    try:
        with SessionLocal() as db:
            run = inception.start(db, db.get(Project, project_id), actor, models)
        run = _wait(run.id)
        with SessionLocal() as db:
            approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id))
            inception.decide(db, approval, "approve", "Example: approved to show the next stage", actor)
        with SessionLocal() as db:
            key = EXAMPLES[example].PROJECT["requirement_to_analyse"]
            requirement = db.scalar(select(Requirement).where(Requirement.project_id == project_id, Requirement.key == key))
            run = analysis.start_analysis(db, requirement, actor, models=models)
        _wait(run.id)
    except Exception:  # noqa: BLE001
        logger.exception("Building example %s failed", example)
