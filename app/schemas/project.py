import uuid
from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

ProjectStatus = Literal["active", "paused", "archived"]

class ProjectBrief(BaseModel):
    """What the agents need to understand a new project idea."""
    problem: str = Field(default="", max_length=10000, description="The problem the project solves, and for whom")
    target_users: str = Field(default="", max_length=5000, description="Who will use it; roles and their context")
    goals: list[str] = Field(default_factory=list, max_length=30, description="Outcomes the project must achieve")
    examples: list[str] = Field(default_factory=list, max_length=30,
                                description="Concrete usage examples or scenarios, one per item")
    constraints: str = Field(default="", max_length=10000, description="Budget, deadlines, technology, regulation, ...")
    success_metrics: list[str] = Field(default_factory=list, max_length=30, description="How success will be measured")
    # The scope the owner already knows; every agent receives these and must cover each item
    main_requirements: list[str] = Field(default_factory=list, max_length=60,
                                         description="Main requirements the product must meet, one per item")
    pages: list[str] = Field(default_factory=list, max_length=60,
                             description="Pages (web) with their specification, e.g. 'Price history: lowest, highest, dates'")
    screens: list[str] = Field(default_factory=list, max_length=60,
                               description="Screens (app) with their specification, e.g. 'Scan: camera view, barcode frame'")
    features: list[str] = Field(default_factory=list, max_length=60, description="Important features, one per item")
    notes: str = Field(default="", max_length=10000)


class ProjectLink(BaseModel):
    url: str = Field(pattern=r"^https?://\S+$", max_length=2000)
    title: str = Field(default="", max_length=200)
    kind: Literal["benchmark", "competitor", "inspiration", "reference", "documentation"] = "benchmark"
    notes: str = Field(default="", max_length=2000)


SKIPPABLE = ("business_analyst", "ux_designer", "solution_architect", "qa_tester", "scrum_master")


class AnalysisOptions(BaseModel):
    """How requirement analyses run in this project."""
    quality: Literal["full", "light", "functional", "off"] = Field(
        default="light", description="QA Engineer: full (every kind of scenario), light (essential scenarios, no new "
                                     "constraints), functional (only that it works), off (skipped)")
    testing: Literal["basic", "important", "advanced", "professional", "legendary", "standard", "thorough"] = Field(
        default="basic", description="The testing level: which testing rules apply (that tier and the ones below), in "
                                     "analysis and after implementation: basic (main success paths; fast, few tokens), "
                                     "important, advanced, professional, legendary")
    agent_work: Literal["folder", "answer"] = Field(
        default="folder", description="How the developers and the Tester work when they are Claude Code: folder (in a "
                                      "copy of the task's branch, editing files and running the tests themselves, "
                                      "like Claude Code in an IDE) or answer (one answer with whole files per call)")
    skip: list[Literal["business_analyst", "ux_designer", "solution_architect", "qa_tester", "scrum_master"]] = Field(
        default_factory=list, description="Analysis agents that do not run (the Product Owner always runs)")
    graphic_designer: bool = Field(default=False, description="Optional Graphic Designer: logos, icons, illustrations "
                                                              "and animations for tasks that need them, on request")
    task_ux_designer: bool = Field(default=False, description="Optional UX Designer for tasks: how a task works "
                                                              "(flow, states, messages), on request")
    ui_designer: bool = Field(default=False, description="Optional UI Designer: how a task's screens look and respond "
                                                         "(HTML mockups), on request")


class ProjectCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    name_en: str = Field(default="", max_length=200, description="English name; its slug is the machine name (folders)")
    description: str | None = Field(default=None, description="The idea in a few sentences")
    brief: ProjectBrief = Field(default_factory=ProjectBrief)
    links: list[ProjectLink] = Field(default_factory=list, max_length=30)
    skip_inception: bool = Field(default=False, description="Skip the idea analysis (e.g. for an existing product)")
    language: Literal["en", "ar"] = Field(default="en", description="Language the agents write in for this project")
    analysis_options: AnalysisOptions = Field(default_factory=AnalysisOptions)

class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    name_en: str | None = Field(default=None, max_length=200)
    description: str | None = None
    status: ProjectStatus | None = None
    brief: ProjectBrief | None = None
    links: list[ProjectLink] | None = Field(default=None, max_length=30)
    language: Literal["en", "ar"] | None = None
    analysis_options: AnalysisOptions | None = None

class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    name_en: str = ""
    machine_name: str = ""
    description: str | None
    status: str
    source_type: str | None = None
    repository_url: str | None = None
    repository_branch: str | None = None
    import_status: str
    import_stage: str | None = None
    import_progress: int = 0
    import_error: str | None = None
    credential_id: uuid.UUID | None = None
    source_metadata: dict
    brief: dict = Field(default_factory=dict)
    links: list = Field(default_factory=list)
    inception_status: str = "not_started"
    language: str = "en"
    analysis_options: dict = Field(default_factory=dict)
    created_at: datetime

class ProjectSummary(ProjectRead):
    requirements_count: int
    workflow_runs_count: int
    agent_runs_count: int

class RequirementCreate(BaseModel):
    title: str = Field(min_length=2, max_length=250)
    description: str = Field(min_length=5, max_length=50000)
    source: str = "user"
    priority: Literal["low", "medium", "high", "critical"] = "medium"

class RequirementRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    project_id: uuid.UUID
    key: str
    analysis_status: str
    title: str
    description: str
    source: str
    priority: str
    status: str
    created_at: datetime
    analysis: dict | None = Field(default=None, description="Queue position or agent at work, and the finished result")
    produced: dict | None = Field(default=None, description="The epics, stories and tasks its analysis produced")


class RepositoryImportRequest(BaseModel):
    repository_url: str = Field(min_length=12, max_length=1000)
    branch: str | None = Field(default=None, max_length=255)
    credential_id: uuid.UUID | None = Field(default=None, description="Stored credential for a private repository")
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = None

class ProjectImportResult(ProjectRead):
    workspace_ready: bool
    detected_languages: list[str] = Field(default_factory=list)
    file_count: int = 0
    readme_excerpt: str | None = None

class ProjectContextRead(BaseModel):
    project_id: uuid.UUID
    name: str
    description: str | None
    source_type: str | None
    repository_url: str | None
    repository_branch: str | None
    import_status: str
    detected_languages: list[str]
    file_count: int
    readme_excerpt: str | None
    files: list[str]


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    project_id: uuid.UUID | None
    actor: str
    action: str
    entity_type: str
    entity_id: str | None
    before: dict | None
    after: dict | None
    created_at: datetime


class RetryImportRequest(BaseModel):
    credential_id: uuid.UUID | None = Field(default=None, description="Attach or replace the credential before retrying")


class ImportStatusRead(BaseModel):
    project_id: uuid.UUID
    import_status: str
    import_stage: str | None
    import_progress: int
    import_error: str | None
    file_count: int | None = None
    detected_languages: list[str] = Field(default_factory=list)
    excluded_secret_files: list[str] = Field(default_factory=list)


class CredentialCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    host: Literal["github.com", "gitlab.com", "bitbucket.org"]
    token: str = Field(min_length=10, max_length=4000, description="Access token; stored encrypted, never returned")


class CredentialRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    host: str
    token_hint: str
    created_by: str
    created_at: datetime
    last_used_at: datetime | None
