from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    app_name: str = "AI Software Team API"
    app_env: str = "local"
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"
    workspace_root: str = "/workspace"
    # Project files: a readable copy of every analysis in a host folder (bind mount); empty or missing folder = off
    # Longest context (characters) given to one agent; earlier agents' outputs are shortened to fit
    agent_context_max_chars: int = 120000
    # digest: each agent gets what it needs from the earlier agents' outputs; full: everything (larger prompts)
    agent_context_mode: str = "digest"
    project_files_dir: str = "/project-files"
    project_files_host_path: str = ""
    # Shown on the Files and storage page so you know where the Docker volumes are on the host
    workspace_volume: str = "ai-software-team_project_workspaces"
    workspace_volume_path: str = "/var/lib/docker/volumes/ai-software-team_project_workspaces/_data"
    database_volume: str = "ai-software-team_postgres_data"
    import_max_archive_mb: int = 250
    import_max_concurrent: int = 2
    credentials_encryption_key: str | None = None
    database_url: str = "postgresql+psycopg://ai_team:change-this-local-password@localhost:5432/ai_software_team"
    admin_username: str = "admin"
    admin_password: str | None = None
    jwt_secret: str | None = None
    access_token_expire_minutes: int = 480
    llm_default_mode: str = "hybrid"
    llm_cloud_provider: str = "anthropic"
    llm_cloud_base_url: str | None = None
    llm_cloud_api_key: str | None = None
    llm_cloud_model: str | None = None
    llm_local_provider: str = "ollama"
    llm_local_base_url: str = "http://localhost:11434/v1"
    llm_local_model: str | None = None
    llm_local_agents: str = ""
    llm_local_num_ctx: int = 16384  # Ollama context window per call; more needs more memory
    llm_local_temperature: float = 0.2
    # Non-interactive agents (Claude Code `claude -p`, Gemini CLI, Cursor Agent) through the agent bridge on the host
    agent_bridge_url: str = "http://host.docker.internal:8092"
    agent_bridge_token: str | None = None
    agent_cli_default: str = "claude:haiku"  # used when LLM_DEFAULT_MODE=agent
    agent_cli_agents: str = ""  # agents that use the non-interactive agent whatever the mode, e.g. "product_owner,ux_designer"
    agent_cli_timeout_seconds: int = 900
    llm_cloud_effort: str = "high"
    llm_max_tokens: int = 16000
    llm_timeout_seconds: float = 600.0
    analysis_max_concurrent: int = 2
    simulation_delay_seconds: float = 0.8
    skills_source_dir: str = "/skills-source"
    skill_max_chars: int = 12000
    skill_auto_improve_threshold: int = 3
    llm_web_research: bool = False
    inception_gate: bool = True
    project_max_images: int = 12
    project_max_image_mb: int = 5
    # Phase 5: where agents' code runs. "process" runs inside the API container and accepts only simulated
    # agent output on platform-created repositories; "docker" sends every command to the executor service.
    execution_backend: str = "process"
    executor_url: str = "http://executor:8090"
    executor_token: str | None = None
    sandbox_timeout_seconds: int = 300
    test_timeout_seconds: int = 60  # each test's own limit (Flutter, Dart, Node): a hanging test fails fast; 0 = off
    execution_max_concurrent: int = 2
    dev_max_attempts: int = 2
    # Phase 6: after a developer agent's change passes its own tests, reviewers and the Tester run automatically.
    auto_quality: bool = True
    # Requirement analysis and the developer agents wait until the project's technology is chosen (the Technology step)
    require_technology: bool = True
    # Code agents (developers, reviewers, Tester) on Claude Code read the project folder with read-only tools
    agents_read_project: bool = True
    # Developers and the Tester on Claude Code work in a copy of the task's branch like Claude Code in an IDE: they edit
    # files and run the task's tests themselves (tools/task-test.sh -> the platform's sandbox), in one session. A
    # project can turn it off (analysis option agent_work = "answer"). The bridge reaches the API at this address.
    agent_work_api_url: str = "http://127.0.0.1:8000"
    agent_work_timeout_seconds: int = 2700  # one working session
    agent_work_max_turns: int = 120
    agent_work_test_timeout_seconds: int = 300  # one run of the test script (a stuck test must not hold the session)
    simulate_agent_work: bool = False  # tests: the simulated developer and Tester work in the folder too
    qa_max_failed_rounds: int = 2  # failed review/test rounds before the task goes to human review
    # Phase 7: how often and how long to watch a pull request's GitHub checks (0 = only on request)
    release_poll_seconds: int = 20
    release_poll_minutes: int = 60
    # Phase 3: UX review of built screens. Screenshots need EXECUTION_BACKEND=docker and a Playwright image that the
    # executor allows (SANDBOX_EXTRA_IMAGES), e.g. mcr.microsoft.com/playwright/python:v1.49.0-noble. Empty = no screenshots.
    ux_screenshot_image: str = ""
    # Phase 8: prices for the cost report, JSON {"model": [USD per million input tokens, per million output tokens]}.
    # Empty: the report shows tokens only. Simulated runs never cost anything.
    model_prices: str = ""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

settings = Settings()
