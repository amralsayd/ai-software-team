# AI Software Team

**English** | [العربية](README-AR.md)

Local-first, hybrid-LLM Multi-Agent Software Development Platform: a team of AI agents takes a product idea through
idea analysis, requirements, backlog, delivery plans, sprints, development, review, independent testing and releases,
with a person approving every step.

**Status (31 December 2026):** used to build real projects (Flutter mobile apps, websites, Python services) with Claude
Code through the agent bridge, or in simulation mode with no model at all. 353 tests pass.

### What it does
- **The agent team:** idea analysis, then requirement analysis by a Product Owner, Business Analyst, UX Designer,
  Solution Architect, QA Engineer and Scrum Master; a ready backlog of epics, stories and tasks.
- **Delivery:** phased delivery plans, sprints run by the agents (in dependency order, cards that touch the same files
  one after another), a task board and a live console for every run.
- **Development like Claude Code in an IDE:** each developer and the Tester work in a copy of the task's branch,
  read only what they need, edit files and run the tests themselves in a sandbox with no network; the platform then
  checks the change again (tests, conflict markers, test rules) before review.
- **Quality:** code, security and UX reviewers, an independent Tester, bugs and a limited rework loop; testing levels
  (basic to legendary) and a testing-rules catalog per technology, with per-project overrides.
- **Releases:** versions built from the done tasks (an APK for Flutter apps), pull requests with CI.
- **Shared project context:** every agent reads the project's knowledge, decisions, pitfalls, hand-offs and backlog.
- **Your machine stays in control:** per-project resources (stop, release keeping data, remove with a backup),
  small sandbox images, users with roles and permissions, an Arabic interface.

### Screenshots

| | |
|---|---|
| ![Requirements analysis](docs/screenshots/en-requirements.png) | ![Backlog](docs/screenshots/en-backlog.png) |
| Requirements and their analysis | The backlog of epics, stories and tasks |
| ![Delivery plans](docs/screenshots/en-plans.png) | ![Sprints](docs/screenshots/en-sprints.png) |
| Delivery plans | Sprints run by the agents |
| ![Testing rules](docs/screenshots/en-testing-rules.png) | ![Resources](docs/screenshots/en-resources.png) |
| Testing rules by technology and priority | A project's resources: stop, release, remove |

The screenshots show the simulated example project. Plans and history: [docs/planning](docs/planning) (Arabic).

## Stack
- Python 3.12, FastAPI
- PostgreSQL 16
- SQLAlchemy 2 + Alembic
- Docker Compose
- Claude via the official Anthropic SDK, Ollama locally, and a built-in agent simulator
- GitHub Actions CI

## Quick start
1. Install Docker Engine and Docker Compose plugin.
2. Clone the repository: `git clone https://github.com/amralsayd/ai-software-team.git` and enter `ai-software-team`.
3. Run `cp .env.example .env`.
4. Edit `.env`; set a strong `POSTGRES_PASSWORD`, an `ADMIN_PASSWORD` (12+ characters) and a `JWT_SECRET` (32+ characters).
   The API refuses to start without them. Generate values with
   `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
5. Run `docker compose up --build -d`.
6. Check `docker compose ps` and `docker compose logs -f api`.
7. Open http://localhost:8000/docs.

Health endpoints:
- http://localhost:8000/health
- http://localhost:8000/ready

## Authentication

See also [Users, roles and permissions](#users-roles-and-permissions).
Every `/api/v1` endpoint except `/api/v1/auth/login` requires a bearer token. `/health` and `/ready` stay public.
In Swagger (`/docs`) use the **Authorize** button with the admin username and password.

```bash
export TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -d username=admin --data-urlencode "password=$ADMIN_PASSWORD" | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
export AUTH="Authorization: Bearer $TOKEN"
```

The examples below assume `-H "$AUTH"` is added to every `curl` call.

## First API calls
Create project:
```bash
curl -X POST http://localhost:8000/api/v1/projects -H "$AUTH" \
 -H 'Content-Type: application/json' \
 -d '{"name":"Task Management MVP","description":"Foundation validation project"}'
```
List projects:
```bash
curl -H "$AUTH" http://localhost:8000/api/v1/projects
```
List agent roles:
```bash
curl -H "$AUTH" http://localhost:8000/api/v1/agents
```

## Local Python development
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Set DATABASE_URL to a reachable PostgreSQL instance.
alembic upgrade head
uvicorn app.main:app --reload
pytest
```

## Migrations
```bash
alembic revision --autogenerate -m "describe change"
alembic upgrade head
```
Do not use `create_all()` as a production migration strategy.

## Hybrid LLM
See [Models](#models) and [Choosing models](#choosing-models). Settings:
- Cloud: `LLM_CLOUD_PROVIDER`, `LLM_CLOUD_BASE_URL`, `LLM_CLOUD_API_KEY`, `LLM_CLOUD_MODEL`
- Local: `LLM_LOCAL_BASE_URL`, `LLM_LOCAL_MODEL`
- Optional Ollama service: `docker compose --profile local-llm up -d ollama`

Never commit `.env`, API keys, tokens, or private keys.

## GitHub
```bash
git init
git add .
git commit -m "chore: initialize AI Software Team foundation"
git branch -M main
git remote add origin https://github.com/<ACCOUNT>/<REPOSITORY>.git
git push -u origin main
```
Protect `main`, require pull requests and CI checks, and store secrets in GitHub Actions secrets only when required.

## Scope boundary
Included: API foundation, database, migrations, single-admin JWT authentication, audit log, projects with a rich brief and idea analysis, background project import (public and private Git, ZIP), encrypted repository credentials, requirement analysis by six agents (UX included) with knowledge links and reports, agent history and per-agent model choice, deliverable exports, skills, Arabic/English UI and per-project language, sprint planning and the task state machine with its board, development agents working in per-task Git worktrees with a process or Docker sandbox, code and security review, independent testing with bugs and a limited rework loop, releases through a GitHub pull request with CI and two approvals (or a local simulation), a web UI at `/ui`, CI.
Not included yet: a GitHub App (tokens are used for now), analysis of imported code, production deployment.

## Security
- Archived projects are read-only; restore them before making changes (writes return HTTP 409).
- Every state-changing action is written to `audit_logs` with actor, before and after values: `GET /api/v1/projects/{id}/audit-logs`.
- Credential files (`.env`, `.env.*` except templates such as `.env.example`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, SSH private keys, `.npmrc`, `.netrc`, ...) are never kept in imported workspaces. Their paths are listed in `source_metadata.excluded_secret_files`.
- The API container runs as an unprivileged `app` user.

This is a local development foundation, not production-hardened. PostgreSQL and API bind to localhost. Never run agent-generated code in the API container. Future code workers must be isolated, resource-limited, and deny network access by default.

## Multi-project management
The API supports multiple independent projects. Every requirement, workflow run, approval, and agent run is associated with a `project_id`; use the project-specific endpoints so work remains scoped to the selected project.

Project management endpoints:
- `POST /api/v1/projects` — create a project.
- `GET /api/v1/projects` — list all projects; optional filters: `?status=active` and `?search=portal`.
- `GET /api/v1/projects/{project_id}` — get one project.
- `PATCH /api/v1/projects/{project_id}` — update its name, description, or status (`active`, `paused`, `archived`).
- `POST /api/v1/projects/{project_id}/archive` — archive without deleting project data.
- `POST /api/v1/projects/{project_id}/restore` — restore an archived project.
- `GET /api/v1/projects/{project_id}/summary` — counts requirements, workflow runs, and agent runs.

Example: create two separate projects:
```bash
curl -X POST http://localhost:8000/api/v1/projects \\
 -H 'Content-Type: application/json' \\
 -d '{"name":"Customer Portal","description":"Customer-facing portal"}'

curl -X POST http://localhost:8000/api/v1/projects \\
 -H 'Content-Type: application/json' \\
 -d '{"name":"Mobile Application","description":"iOS and Android application"}'

curl 'http://localhost:8000/api/v1/projects?status=active'
```

Use the UUID returned when creating a project in all subsequent project-scoped requests. Archiving is preferred to deletion because it preserves the project's history and related data. A visual project switcher/dashboard is a frontend feature and is not included in this API-only foundation yet.


## Terminology

- **Base project**: this platform, `ai-software-team`.
- **Projects**: the internal projects developed *through* the base project. Requirements, analyses, backlogs,
  deliverables and project skills all belong to a project.

## Try it: web UI and simulation mode

Open http://localhost:8000/ui/ and sign in with `ADMIN_USERNAME` / `ADMIN_PASSWORD` from `.env`.
**How it works** (top bar) is a guide built from the running system: getting started, the stages a task goes
through (available now vs planned), every agent's role, inputs, effect on the task, default model and skills,
deliverables and quality gates (`GET /api/v1/guide`). Each analysed requirement also shows **what each agent
contributed to this task**: counts of what it added, with its model and skills
(`GET /api/v1/projects/{id}/requirements/{R-n}/impact`).
Create a project, add a requirement, choose models (for all agents or per agent), analyse, review the
backlog, approve or request changes, generate deliverables, and manage the project's skills.

With `LLM_DEFAULT_MODE=simulation` (the default in `.env.example`) no model is called: a simulator answers for
every agent from the requirement text, consistently enough to pass all validation, so the whole workflow can be
tried without an API key or cost. You can also pick "Simulated <model>" per agent. Simulated runs are labelled
everywhere (UI badges, run details, reports). `SIMULATION_DELAY_SECONDS` slows agents down to watch progress.

## Arabic version and the Arabic example project

- **UI:** the "العربية / English" button in the top bar switches the whole interface (right to left in Arabic);
  the choice is remembered. The guide is available in Arabic (`GET /api/v1/guide?lang=ar`).
- **Project language:** each project has `language` (`en` or `ar`). Agents write every text value in it (keys, refs,
  enum values, API paths and code stay in English). For Arabic projects the analysis report, task briefs, idea
  report, Excel workbook (sheet names, headers, right-to-left sheets), diagrams, screen flows, integration guide and
  HTML prototype (`dir="rtl"`) come out in Arabic.
- **Simulation in Arabic:** the simulator answers in Arabic for Arabic projects (roles and keywords taken from Arabic text).
- **Example project:** "بوابة طلبات الإجازات" (employee leave-request portal), added from the sidebar or with
  `POST /api/v1/projects/examples/arabic-leave-portal`. Its brief, idea analysis and the analysis of R-1 are
  handwritten Arabic (served by an internal "example" provider and labelled simulated); the workflow, validation,
  linking and reports are the real ones. It ends with R-1 waiting for your decision and R-2…R-4 ready to analyse.

## Starting a project: brief and idea analysis

A new project is created with a **brief**: the idea, problem, target users, goals, examples, constraints, success
metrics and notes, plus **benchmark / competitor / inspiration / reference links** and **images** (mockups,
sketches, screenshots; PNG, JPEG, GIF, WebP, up to `PROJECT_MAX_IMAGES` × `PROJECT_MAX_IMAGE_MB`).

Then comes the **idea analysis**, the first stage of every new project:

| Agent | Produces |
|---|---|
| Idea Analyst | Problem and value restated, brief clarity score (1–5) and gaps, assumptions with how to validate them, risks, questions |
| Market Researcher | Similar ideas (known products, your benchmark links, similar projects on this platform), a review of every link, market gaps, differentiators, originality (novel / differentiated / crowded / duplicate) |
| Product Strategist | Vision, personas, MVP in/out of scope, proposed first requirements, success metrics, recommendation (proceed / refine / reconsider), refined brief, the suggested technology (Flutter mobile app, website, or Python service) with the reason |
| Experience Designer | The user journey before any requirement: entry points and the screen each lands on, the initial screens (SC-n, first-run ones marked), the main flows step by step, first-run experience, navigation, UX questions. Requirement analysis receives it, so its UX Designer reuses the same screens |

Similar projects on the platform are found by word overlap between briefs. Agents receive the images (Claude reads
them; local models get the captions). With `LLM_WEB_RESEARCH=true` the Market Researcher may search the web
(Claude only; not yet tried against the live API). In simulation mode no market search happens and the report says so.

You approve (the proposed features become requirements R-1, R-2, ...), request changes, or reject. With
`INCEPTION_GATE=true` (default) requirement analysis waits until the idea is approved or the stage is skipped
(`POST /projects/{id}/inception/skip`; imported projects start as skipped).

### Technology & first version

Right after the idea (approved or skipped), and **before any requirement is analysed or any code written**, the Idea
page shows the step **🧱 Technology & first version** (`GET/PUT /projects/{id}/technology`):

1. **The technology is suggested**: by the Product Strategist (saved when you approve the idea), else from the words
   of the idea and brief (app, Android, mobile → Flutter; website, page → web; API, service, bot → Python). You
   confirm it or choose another, with notes for the agents (e.g. the minimum Android version).
2. **The project's first output is made from it**, in the background: the app started from the technology's template,
   a *hello world* that shows the project's name and idea, built and tested the right way in the sandbox (Flutter:
   `flutter create` for Android, a first page, right-to-left for an Arabic project, and a widget test; web:
   `web/index.html` with a `node:test` test; Python: an `app/` package with a unittest test). It is committed on
   `develop`, where every task starts.
3. **It becomes the first version (v1)**, and a Flutter app is built into its APK. So you see straight away that
   the project is set up for the right product (*📱 Download the app*), and every later version builds on it.

With `REQUIRE_TECHNOLOGY=true` (default) requirement analysis and the developer agents wait for this step (409
"Choose the project's technology first"). Every agent then follows the technology (see *Code & run tab*).

| Endpoint | Purpose |
|---|---|
| `POST /projects` (with `brief`, `links`, `skip_inception`) · `PATCH /projects/{id}` | Create / edit the brief |
| `POST /projects/{id}/assets` · `GET /projects/{id}/assets` · `GET /project-assets/{id}/file` · `DELETE ...` | Images |
| `POST /projects/{id}/inception/analyze` · `GET /projects/{id}/inception` · `POST /inception-runs/{id}/resume` | Idea analysis |
| `POST /approvals/{id}/decision` (`create_requirements`, `apply_brief`) | Decide on the idea |
| `POST /approvals/{id}/answers` (`answers`, `comment`, `save_only`) | Answer the agents' questions and continue |
| `POST /projects/{id}/inception/analyze` (`from_step`) | Rerun from one agent, reusing the earlier agents' outputs |

### Scope fields, and editing the brief in place

- **Main requirements, Pages, Screens, Features** (`brief.main_requirements`, `pages`, `screens`, `features`; one
  item per line, a page or screen with its specification, e.g. *Scan: camera view, barcode frame, manual entry*).
  Each is its own section of the brief the agents read, like the other fields: the Idea Analyst checks them, the
  Product Strategist covers every item in the proposed requirements, and the Experience Designer turns each page and
  screen into a screen of the journey. Requirement analysis receives them too.
- **Edit in place:** *Edit brief* on the Idea tab turns every field into an editable box. *Save* keeps the changes;
  *Save and re-analyse* runs the idea analysis again with the updated brief (earlier answers are kept; a waiting
  analysis is replaced; an approved idea gets an improvement round). Links, language and images stay in the full form.

### Answering the agents' questions, refining the brief, rerunning a step

- **Questions:** while an idea or requirement analysis waits for your decision, its questions (Idea Analyst;
  Product Owner and Business Analyst gaps) appear as a form. Agents suggest 2–5 answers per question, shown as a
  single choice or several (`multiple`), plus a box for your own words. *Save answers* keeps a draft; *Send answers and continue*
  sends them back to the agents, which analyse again. Every answer is kept for later rounds (`answers` on the run,
  a `# Owner answers to earlier questions` section in the agents' context), so a question is never asked twice.
  Saved answers are kept whatever you decide (approve, reject or request changes), and a decision first saves
  what you typed.
- **Add features or requirements** (Idea page, `POST /projects/{id}/features`): *add it to the idea and re-analyse*
  from the agent you choose (it becomes a requirement card when you approve, even if the strategist left it out), or
  *create the requirement card now* and optionally analyse it straight away with the requirement agents, choosing
  the model per role.
- **Refined brief:** the Product Strategist also returns `refined_brief`, the brief rewritten to match the analysis
  and your answers. The Idea tab shows it next to the current brief; approving applies it (untick to keep yours).
  The previous brief is kept in the audit log (`project.brief_refined`).
- **Rerun from a step:** *Start from* reruns from the Market Researcher or Product Strategist, reusing the earlier
  outputs (shown as *reused*). A new run replaces one still waiting for a decision (its approval becomes
  *superseded*).
- **Improve an approved idea:** re-analysing an approved idea keeps it approved while it runs; approving the new
  round updates the brief and adds only the requirements whose titles do not exist yet; rejecting it changes nothing.

### Many requirements at once, stopping and retrying, model order

- **Several at once:** the Requirements tab adds several requirements in one form (`POST /projects/{id}/requirements/bulk`,
  optionally `analyse: true`) and analyses the selected ones with one choice of models and effort
  (`POST /projects/{id}/requirements/analyze`, `keys` or all not analysed yet); each gets its own run. The Idea page
  adds several features at once the same way.
- **Stop and retry another model:** a running agent's block has *Stop* (`POST /workflow-runs/{id}/stop`; a
  non-interactive agent's whole process group is killed through the bridge's `/cancel`). The run stops with the
  finished agents' outputs and the inputs kept; the stopped agent's block offers *Retry with this model* (model and
  effort), which resumes from that agent (`POST /workflow-runs/{id}/resume` or `/inception-runs/{id}/resume` with
  `agent_key` and `choice`).
- **Models:** listed cheapest first (Haiku, Sonnet, Opus, Fable), Haiku by default (`LLM_CLOUD_MODEL`,
  `AGENT_CLI_DEFAULT=claude:haiku`), each with its own colour; every agent block shows the model with its effort.
  Claude Code also takes an effort (`--effort low|medium|high|xhigh|max`).

## Console: terminal output while agents work

Every run has a **console** (`GET /workflow-runs/{id}/console?after=<last line id>`), shown live in a dark terminal
panel under the pipeline (idea and requirement analysis) and in the development-task panel. It adds lines one by one
and keeps following the latest line (*↓ Latest* brings you back after scrolling up). It is collapsed by default, with
its live dot and line count visible; opening or closing it is remembered. While a run is going only the pipeline card
(or the design variants) refreshes, without taking the focus or scrolling the page, so you can keep working elsewhere:

- each agent attempt: agent, model, effort, skills, where it runs, then the time, tokens, repairs or the error;
- non-interactive agents: the exact command line, the host and working folder, and the CLI's own output line by line
  as it runs (`stdout`, `stderr`), with a *still working* line every 10 s. The bridge streams it from
  `POST /run-stream` (NDJSON); an older bridge without it still works through `/run`, without live output;
- development tasks: the sandbox's test command, its output and exit code.

Lines are stored in `console_lines` and copied to the project folder as `console.log` in each run's folder.

## Project files: where inputs, outputs and runs are kept

The database is the source of truth. In addition, every project gets a **readable folder on your machine**,
rewritten after each analysis and decision: `project-files/<machine-name>/` (the slug of the project's
**English name**, e.g. `product-price`; `project-<id8>` when none is given) (bind mount `PROJECT_FILES_HOST_PATH` →
`/project-files`; create it once with `tools/project-files.sh`).

```
README.md, project.json
idea-analysis/NN_date_time/run.json        status, models, reused steps, feedback, answers, decision
idea-analysis/NN_date_time/N_agent/input.md        what the agent was given (instructions + full context)
idea-analysis/NN_date_time/N_agent/output.json     what it returned
idea-analysis/NN_date_time/N_agent/execution.json  where it ran, tokens, time, attempts
idea-analysis/NN_date_time/report.md
requirements/R-n/NN_date_time/...           same layout
tasks/T-n/NN_date_time/                     summary, diff.patch, test-output.txt, commands.json
```

**Where it ran** is recorded on every attempt (`agent_run_attempts.execution`): the simulator inside the API
container, the Claude API or Ollama endpoint, or, for non-interactive agents, the host, user, temporary working folder
(removed after the call) and the exact command line (`claude -p --output-format json ...`, with the long prompt and
schema arguments shortened to their size). Images, imported code, the development repository and deliverables stay in
the Docker volume `project_workspaces` (`/workspace/...`). The project's **Files** tab shows all of it:
`GET /projects/{id}/storage`, `POST /projects/{id}/storage/sync`, `GET /projects/{id}/storage/file?path=...`.

## Who did what: agent + model on every item

Every feature, story, acceptance criterion, UX spec, test scenario and task records the agent run that produced it.
The API returns it as `produced_by` (`agent`, `model`, `effort`, `simulated`, `skills`, `agent_run_id`); the UI
shows it as a coloured badge next to each item (click it to see that agent's exact input and output); the analysis
report and task briefs name the agent, model and skills for each part.

## Skills

Agents apply **skills**: reusable know-how in the Claude Code `SKILL.md` format. The base project imports a skills
catalog (set `SKILLS_SOURCE_DIR`, e.g. Hassan's `.claude/skills`, mounted read-only into the container) at startup
and on `POST /skills/import`, or from an uploaded ZIP (`POST /skills/import/archive`). Each agent has bound skills
whose instructions are added to its system prompt; the skills used are recorded on every agent run.

- **Projects are built on skills from the start**: a new project copies the base project's bindings.
- **Customize per project**: bind other skills, fork a catalog skill and edit it, or write project-only skills;
  the catalog is never changed by a project.
- **Self-improvement**: owner comments (request changes / reject), outputs that needed repair, and remaining
  warnings become feedback for the skills involved. When a skill collects `SKILL_AUTO_IMPROVE_THRESHOLD` items
  in a project (or on `POST .../improve`), the Skill Improver agent proposes a new version; approving it makes it
  the project's version. A project's improved skill can be promoted back to the catalog.
- **Export**: `GET /projects/{id}/skills/export` returns `.claude/skills/<name>/SKILL.md` (+ supporting files)
  and `skills-manifest.json` (which agent uses which skill) for the project's own repository.

| Endpoint | Purpose |
|---|---|
| `GET /skills` · `GET /skills/{id}` · `POST /skills/import` · `POST /skills/import/archive` | Catalog |
| `GET /agent-skills` · `PUT /agent-skills/{agent}` | Default skills per agent |
| `GET /projects/{id}/skills` · `PUT /projects/{id}/agent-skills/{agent}` | Project skills, bindings, feedback, proposals |
| `POST /projects/{id}/skills` · `POST .../skills/{sid}/fork` · `PATCH .../skills/{sid}` | Customize |
| `POST .../skills/{sid}/improve` · `POST /skill-versions/{vid}/decision` · `POST .../skills/{sid}/promote` | Improve, approve, promote |
| `GET /projects/{id}/skills/export` | Export as `.claude/skills` |

## Requirement analysis by the agent team

This is how the platform processes the requirements and tasks that users and project owners enter into
**their** projects (any project managed on the platform, new or imported). Every requirement is analysed by six specialist agents, in order. Each agent receives the requirement,
the project context (imported codebase summary, glossary of concepts, other requirements) and the
output of every agent before it:

| # | Agent | Produces |
|---|---|---|
| 1 | Product Owner | Goals, features, user stories, functional acceptance criteria, concepts, open questions |
| 2 | Business Analyst | Business rules, edge cases, gaps, extra criteria, relations to other requirements |
| 3 | UX Designer | Personas, and per story: user flow, screens, UI states, accessibility (WCAG 2.2 AA), microcopy, UX acceptance criteria, usability risks |
| 4 | Solution Architect | Components, API endpoints, data entities, decisions, technical risks |
| 5 | QA Engineer | Test scenarios per story (functional, edge, negative, UX, accessibility, integration) |
| 6 | Scrum Master | Tasks per story (backend, frontend, ux, testing, devops) with criteria, estimates, dependencies |

Outputs are schema-validated and cross-checked (e.g. every story has a UX spec, a test scenario and tasks;
task dependencies have no cycles). A failing check is sent back to the agent once for repair; what remains
is reported as a warning. Each agent's output is checkpointed, so a failed run resumes where it stopped.

The result is saved as a **draft backlog** with permanent keys (`F-1`, `S-1`, `T-1`), concepts are added
to the project glossary and linked to every requirement, feature, story and task that mentions them,
an analysis report is written, and the run waits for a human decision.

```bash
# Requirements get keys R-1, R-2, ...
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' http://localhost:8000/api/v1/projects/$P/requirements \
  -d '{"title":"Resume exam after disconnection","description":"If a learner loses connection during an exam they continue from the last question","priority":"high"}'

curl -X POST -H "$AUTH" http://localhost:8000/api/v1/projects/$P/requirements/R-1/analyze   # 202 + workflow run
curl -H "$AUTH" http://localhost:8000/api/v1/workflow-runs/<RUN_ID>                          # per-agent progress
curl -H "$AUTH" http://localhost:8000/api/v1/reports/<REPORT_ID>                             # markdown report
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' http://localhost:8000/api/v1/approvals/<APPROVAL_ID>/decision \
  -d '{"decision":"request_changes","comment":"The timer keeps running while offline."}'   # or approve / reject
```

| Endpoint | Purpose |
|---|---|
| `POST /projects/{id}/requirements/{R-n}/analyze` | Start the analysis |
| `GET /workflow-runs/{id}` · `POST /workflow-runs/{id}/resume` | Progress per agent (model, attempts, tokens, warnings); resume a failed run |
| `GET /projects/{id}/requirements/{R-n}/analysis` | Latest run and the backlog it produced |
| `GET /projects/{id}/approvals` · `POST /approvals/{id}/decision` | approve / request_changes (re-analysis with your comment) / reject |
| `GET /projects/{id}/backlog` | Approved features → stories (criteria by kind, UX spec, tests) → tasks |
| `GET /projects/{id}/tasks/{T-n}/brief` | Markdown brief: full trace, criteria, UX, architecture, tests, dependencies, concepts, definition of done |
| `GET /projects/{id}/concepts` · `GET /projects/{id}/concepts/{id}` | Glossary; everything a concept touches and related concepts |
| `GET /projects/{id}/knowledge-graph` | Nodes and typed edges for visualisation |
| `GET /projects/{id}/traceability` | Coverage matrix and gaps (missing UX, tests, tasks) |
| `GET /projects/{id}/reports` · `GET /reports/{id}` | Saved reports (markdown) |

Samples: [analysis report](docs/samples/analysis-report-R-2.md), [task brief](docs/samples/task-brief-T-5.md).

### One requirement at a time: queue, stop, results on the card

Requirements of a project are analysed **one at a time**. Analysing several (or adding several with *Analyse them
right away*) puts them in a queue: the first is **in progress** (`analyzing`, with the agent at work and its step),
the others are **pending** (`pending`, with their place in the queue). When the one in progress finishes, fails or is
stopped, the next pending one starts, in the order they were asked for.

- **Stop one card:** a pending card is cancelled at once and returns to its previous state; the card in progress has
  its agent stopped (a non-interactive agent's process is killed), and can be resumed later
  (`POST /workflow-runs/{id}/stop`).
- **Stop all:** cancels every pending card and stops the one in progress
  (`POST /projects/{id}/requirements/analysis/stop`).
- **Rerun one agent on its own:** each agent's card has *Rerun this agent only* (with the same or another model). A
  new analysis starts with every other agent's output kept as it is; only that agent runs (on a failed analysis, the
  agents that had not run yet run too). The analysis it replaces is closed: a waiting approval becomes *superseded* and
  its draft backlog is discarded. The new one goes through the queue and waits for your decision as usual
  (`POST /workflow-runs/{id}/rerun-agent` with `agent_key` and optional `choice`). Later agents keep their earlier
  output, so after rerunning an early agent (Product Owner, Business Analyst), rerun the later ones if needed.
- **On an approved card** the rerun is a *revision*: the approved analysis and its tasks stay in force while it runs.
  Approving the revision replaces them: the earlier features become *superseded*, their tasks that had not started
  (backlog, outside any sprint) are cancelled, and tasks already started are kept. Rejecting, cancelling or a failure
  leaves the approved analysis as it was.
- **Result on the card:** a finished card shows features, stories, tasks and points, the summary, open questions and
  gaps, time, tokens and the models used (`analysis` in `GET /projects/{id}/requirements`).

### Analysis settings: QA level and agents to skip

Each project chooses, when it is created (or later in *Analysis settings* on the Requirements tab):

- **QA level** for the QA Engineer: *full* (every kind of scenario), *light* (default: one or two scenarios per story,
  no constraints or non-functional targets nobody asked for), *functional* (only that it works), or *off* (the QA
  Engineer does not run). Strict quality checks add time, cost and constraints that are rarely wanted at the start.
- **Agents to skip** (Business Analyst, UX Designer, Solution Architect, QA Engineer, Scrum Master; the Product Owner
  always runs). One analysis can skip more agents too (*Skip* column in the model choice, `models.skip`). A skipped
  agent does not run and costs nothing; its output is empty, later agents are told it was skipped, and its step shows
  *skipped* (`analysis_options` on the project).

Each agent's card shows the **time it took** next to its tokens in and out.

### Digests between agents

Prompts no longer grow agent after agent: each agent gets a **digest** of the earlier outputs, with what it needs
(the Business Analyst gets the Product Owner's output in full; later agents get the stories and criteria, the rules
and edge cases, screen names and states, endpoint paths, scenario titles) instead of everything
(`AGENT_CONTEXT_MODE=digest`, or `full`). On a real Arabic requirement the Scrum Master's context went from 86,984 to
31,609 characters.

### Compact prompts

Agents receive the earlier agents' outputs as **compact JSON** (real UTF-8 text, no indentation; Arabic used to be
written as `\uXXXX` escapes, which made prompts several times longer), and **only the agents before them** (a rerun
agent does not see the outputs of later agents). The other requirements are listed with short descriptions. When a
context is still over `AGENT_CONTEXT_MAX_CHARS` (120,000 characters by default), long texts and lists in the earlier
outputs are shortened step by step, keeping keys, refs and priorities, and the prompt says so. If an agent CLI still
reports *Prompt is too long*, the error suggests lowering the budget or choosing a model with a larger context.

### Choosing models

`GET /api/v1/llm/models` lists the models you can choose, the effort levels, the local Ollama models (if
Ollama is reachable), and each agent's default. Choose per analysis and/or per agent in the `analyze` body:

```json
{"models": {
  "default": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
  "agents": {
    "solution_architect": {"provider": "anthropic", "model": "claude-opus-5-5", "effort": "xhigh"},
    "qa_tester": {"provider": "ollama", "model": "qwen3:14b"}
  }}}
```

The choice is stored on the run, shown in its progress, reused when you request changes, and recorded
on every agent run, so you can compare models on the same kind of work.

### History of agent inputs and outputs

Every model call is stored permanently as an attempt: the exact system prompt and input, the raw and parsed
output, validation problems, model, effort, tokens and duration (including failed and repaired attempts).

| Endpoint | Purpose |
|---|---|
| `GET /projects/{id}/agent-runs?agent_key=&workflow_run_id=&model=` | Agent runs, newest first |
| `GET /agent-runs/{id}` | One run with every attempt in full |
| `GET /projects/{id}/requirements/{R-n}/history` | Timeline: analyses, owner decisions and comments, deliverable jobs, tokens |

### Deliverables: export a requirement as files

After an analysis completes, the platform recommends deliverables that fit the requirement (no API in the
design → no OpenAPI/Postman; no screens → no prototype) and generates the ones you choose:

| Type | Files | Produced by |
|---|---|---|
| `openapi` | `openapi.yaml`, `openapi.json` (validated with openapi-spec-validator; every designed endpoint present), `swagger.html` | API Designer agent |
| `postman_collection` | Postman v2.1 collection from the spec: folders per tag, example bodies, `baseUrl`/`token` variables, 2xx tests | generated |
| `integration_guide` | Markdown guide consistent with the spec | Technical Writer agent |
| `html_prototype` | `index.html`, `styles.css`, `app.js`: offline, every UX screen, state switcher, exact microcopy | UI Prototyper agent |
| `screen_flows` | Flow diagram per story + screens, states, microcopy tables | generated |
| `diagrams` | Mermaid: backlog map, task dependencies, components, ER data model, concept map | generated |
| `excel_workbook` | Stories, criteria, UX specs, tests, tasks, API endpoints, traceability, concepts, open questions | generated |

Figma and rendered images are not produced: Figma's API cannot create designs (import the HTML prototype with
an HTML-to-Figma plugin), and rendering needs a headless browser that is not in the container yet.

| Endpoint | Purpose |
|---|---|
| `GET /projects/{id}/requirements/{R-n}/deliverables/options` | Recommended and available types, with reasons |
| `POST /projects/{id}/requirements/{R-n}/deliverables` | `{"types": [...], "models": {...}}`; omit `types` for the recommended set |
| `GET /deliverable-jobs/{id}` | Progress; each deliverable succeeds or fails on its own |
| `GET /deliverables/{id}/files/{name}` · `GET /deliverables/{id}/download` | One file / ZIP (always downloaded, never rendered by the API) |
| `GET /projects/{id}/requirements/{R-n}/deliverables/bundle` | ZIP of the newest ready file set of every type |

Samples: [docs/samples/deliverables](docs/samples/deliverables).

### Models

Agents call Claude (`claude-opus-5-5` by default, effort `high`, structured JSON output, server-side
refusal fallback) through the official Anthropic SDK. Set `ANTHROPIC_API_KEY` in your shell (passed to the
container) or `LLM_CLOUD_API_KEY` in `.env`. For local models, run Ollama, set `LLM_LOCAL_MODEL`, and either
`LLM_DEFAULT_MODE=local` or list agents in `LLM_LOCAL_AGENTS` (hybrid mode).

## Backlog: the ready epics, stories and tasks

The **Backlog** tab sits between Requirements and Plans. Clicking an epic, story or task (its key or title) opens a
**details dialog** with tabs: *Details* (the full description, criteria, UX spec, test scenarios, estimate,
dependencies, the requirement, parent and children), *Attachments* (chosen designs, the requirement's deliverables),
*History* (analysis and decisions, revisions, requirement changes, status changes, reviews, tests, bugs), *Agent
outputs* (the part of each agent's output that produced the item, with the model) and *Logs* (every run that worked on
it, its agents, times and tokens, and its console) (`GET /projects/{id}/backlog-items/{F-n|S-n|T-n}`). Epics and
stories start collapsed; each task shows what is
attached to it: the chosen design (thumbnail), design variants waiting for a choice, and its latest agent work
(status and commit). It shows the work the approved requirement analyses produced:
**epics** (features) with their requirement, priority, phase and progress; their **stories**; and their **tasks** with
type, points, status, sprint and dependencies. Filter by open / in a sprint / done, or search. It is what the Delivery
Planner plans from (`GET /projects/{id}/backlog`, now with `requirement_key`, `phase`, points and progress per epic and
the sprint of each task).

## Design roles for tasks (optional): Graphic, UX and UI Designers

Three optional roles, each turned on per project in *Analysis settings* (`analysis_options.graphic_designer`,
`task_ux_designer`, `ui_designer`). They never run on their own.

| Role | Designs | Output |
|---|---|---|
| 🎨 Graphic Designer | Logos, icons, illustrations, animations | SVG, PNG, animated GIF (below) |
| 🧭 UX Designer (task) | How the task works: the flow step by step, every state, interactions, messages, accessibility, edge cases | A Markdown spec and a flow diagram (SVG) per variant |
| 🖥 UI Designer | How the task's screens look and respond: layout, components, colour, type, hover / focus / disabled / loading / error states, responsive | Self-contained HTML/CSS mockups (no scripts or external resources), previewed at desktop and mobile width in a sandboxed frame |

**Who chooses the role:** the platform suggests roles from the task's type and text (a frontend or UX task suggests
the UI Designer; a flow, form, sign-in or search suggests the UX Designer; a logo or icon the Graphic Designer, as does
the Scrum Master's `needs_graphics`). In the task's *Design* panel you ask any role yourself, or press *Ask the
suggested roles* (`POST /projects/{id}/tasks/{T-n}/design/suggested`). Either way you then choose the result to use:
one per role and task. The UI Designer works from the UX you chose for the task, when there is one. Chosen designs
are copied into the task's worktree (`assets/design/<T-n>/`, `…/ux/`, `…/ui/`) and the developer is told how to use
each (graphics as they are, the UX flow and states to implement, the UI mockup to match). *Improve* and *Regenerate
with changes* work for every role, also from the task's details dialog (its design attachments).

**The roles build on each other:** Graphic Designer → UX Designer → UI Designer. Each role receives the earlier roles'
results for the task (the chosen design, else the latest result, marked *not chosen yet*): the UX Designer works with
the graphics, the UI Designer with the graphics and the UX. When an earlier role is still working, a later one waits
(*Waiting for the …*) and starts from its result when it finishes; *Ask the suggested roles* therefore runs them in
order. The design panel shows what each role *builds on*.

**Outputs recorded with the task, inputs for the tasks that depend on it:** every task records its outputs (`outputs`):
the designs chosen for it (with their files in the repository) and its last successful development (summary, changed
files, commit, tests, known issues). The record is updated when a design is chosen, unchosen, removed or cleared, and
when development succeeds. The design roles and the developer of a task receive the outputs of the tasks it depends
on (*What the tasks this one depends on produced*). The details dialog shows a task's *Recorded outputs* and its
*Inputs from the tasks it depends on*.

**Running a sprint with the agents:** the Sprints tab's *Sprint run* card runs the sprint (starting it when it is
approved): the tasks go in dependency order through development, code review and testing; a task starts when the
tasks it depends on are done and merged into `sprint/SP-n`, so its worktree starts from their code; independent tasks
run at the same time (up to `EXECUTION_MAX_CONCURRENT`) (`POST /sprints/{id}/run`). *Stop* stops the developer agents
at work (their tasks stay in progress) and starts nothing new; *Resume* goes on from there; the run waits, saying why,
when a person is needed (human review, blocked, a dependency outside the sprint) — act, then resume. *Restart from
scratch* puts every task back to Ready, removes its branches and resets `sprint/SP-n` to the base branch
(`POST /sprints/{id}/restart`). The card shows the order, each task's agent and what it waits for, and the run's
console (which task started, after which, what finished). When every task is done it can make a new version.

**How cards run:** by default a sprint run takes **one card at a time**: each card goes through development, code
review and testing (or reaches a person) before the next one starts; *Independent cards at the same time* runs them
in parallel instead. *Pause after each card* stops the run after every finished card so you can check it; *Next card*
goes on. *▶ Run this card* (in the run's order) runs a single card through the whole pipeline (its dependencies must
be done) (`POST /sprints/{id}/run` with `parallel`, `pause_each`, `only`). Under each card the run lists every agent
that worked on it (developer, reviewers, Tester) with its model, status and time; a click opens that call's exact input
and output. When the run waits, it says why for each card (for example "cannot start: … Docker sandbox").

**The sprint run's console** shows the agents' own output for every card (each line marked with the card, e.g. `T-73`,
and the agent): the developer's terminal, its test commands, the reviewers and the Tester, live, next to the run's
own steps. Each card's time is kept: the order list shows when it started and finished and how long it took (so far,
while it is going), and its "→ done" line ends with the time it took. A card left in review or testing with no agent
at work (a server restart ended it) gets its review or tests started again by the run (`↻` in the console), instead of
the run waiting for ever. Binary files in a change (images) are named in the reviewers' context but not pasted into it,
and an unexpected error in an agent call fails the call (the card goes to human review with the reason) instead of
leaving it "running".

**The Docker sandbox in this installation:** `.env` sets `EXECUTOR_TOKEN`, `DOCKER_GID` and
`COMPOSE_FILE=docker-compose.yml:docker-compose.executor.yml`, so `docker compose up -d` always starts the executor and
the API runs agents' code in sandbox containers (`EXECUTION_BACKEND=docker`): no network, read-only root, CPU, memory
and time limits. Code written by a real model (Claude Code, the Claude API, Ollama) runs only there.

**Models for a whole sprint:** the run's *Models and options for this sprint* chooses one model for every agent, or a
model per agent (Backend and Frontend Developers, Code, Security and UX Reviewers, Tester). The choice is saved with
the sprint (`sprints.models`) and used by every agent working on its tasks — also when a developer fixes a reported
bug, or a task is run by hand; a model chosen on a task's card wins for that task.

**Deleting a sprint:** *Delete sprint* (on the run card, a waiting sprint plan, or a previous sprint;
`DELETE /sprints/{id}`) sends its tasks that are not done back to the backlog, removes its branches and worktrees and
withdraws a waiting sprint plan. Done tasks whose code is in a version stay done; done tasks whose code is in no
version yet would lose it, so the deletion asks again (`force=true` sends them back to the backlog). Refused while
agents work on the sprint.

**Who implements a task:** each card has 🤖 *agent and model*: the Backend or Frontend Developer and a model, or the
defaults (the task type's agent; a type without one, such as testing, goes to the Backend Developer in a sprint run)
(`PUT /projects/{id}/tasks/{key}/agent`). A running agent has *Stop* (`POST /executions/{id}/stop`), and *Logs and
output* opens its console, commands, test output, diff and the agent's input and output. Cards can be dragged to
another column (a note, the assignee or the test result is asked for when the move needs one).

**Releases (versions of the project):** the Releases tab shows where the project's code is and its versions. A
version starts from the previous one (the base branch) and adds chosen done tasks — a whole sprint, or epics,
stories or tasks (their unreleased dependencies come along) — in dependency order, each as the change its merge
brought to its sprint branch; the base branch moves to it, it is tagged `vN`, and the next sprint starts from it
(`POST /projects/{id}/versions`). The project folder (the project files folder, else `.project-versions/<project>` in
the workspace) holds `workspace/` and `releases/vN/` (each version's files); a version can be downloaded as a ZIP.

**The project folder** (e.g. `project-files/product-price/`) is laid out like a project you open in an IDE:

| In the folder | What it is |
|---|---|
| `CLAUDE.md` | the project, where everything is, the Git workflow and the open tasks (Claude Code reads it) |
| `analysis/` | the backlog as Markdown with statuses: `BACKLOG.md`, `requirements/R-n.md`, `epics/`, `stories/`, `tasks/T-n.md`, `sprints/SP-n.md`; `runs/` holds every agent run (inputs, outputs, reports); `prompts/` the prompts for Claude Code |
| `docs/` | what was delivered: `HOW-TO-RUN.md`, `releases/vN.md`, `tasks/T-n.md` for each done task |
| `source/` | the code: the Git repositories (below) |
| `releases/vN/` | the files of each version |

`analysis/` and `docs/` are rewritten from the database a moment after each change (editing them changes nothing in
the platform); `source/` is the real code. Folders made before this layout move to it when the app starts
(`workspace/` becomes `source/`, the run folders go to `analysis/runs/`), and files in the folder are kept writable for
you, so you (and Claude Code on your computer) can work in `source/`.

**Prompt for Claude Code** (🧑‍💻 on each task card and on the sprint run): a prompt to do the task, or the sprint's
remaining tasks in order, yourself with Claude Code in the real project, saved as `analysis/prompts/T-n.md`, with the
command that opens it: `cd <project folder> && claude "Read analysis/prompts/T-n.md and do what it says"`. Claude Code
then works as in any project: it reads `CLAUDE.md`, the analysis and the code itself, works on a branch `work/T-n`
from `develop` and merges it into `develop`, where the agents and the next version take it
(`GET /projects/{id}/tasks/{key}/claude-prompt`, `GET /sprints/{id}/claude-prompt`).

**The project's source code with Git** (`<project folder>/source`, e.g. `project-files/product-price/source`):
the project's own Git repository is the source of truth for its code. The agents start from it and their work comes
back to it, like any project in development:

| In `source` | What it is |
|---|---|
| `develop` (checked out) | the latest development: every finished sprint merged in (`Merge sprint/SP-n into develop`), and your own commits |
| `main` | the released code (the latest version) |
| `feature/T-n` | each task's feature branch: the developer agent's commits with the files it added and changed, and its fixes after review or testing |
| `sprint/SP-n` | each sprint's integration branch, started from `develop`: every done task merged in (`Merge T-n into sprint/SP-n`) |
| tag `vN` | each release: when a sprint run finishes (with *Make a new version*) or a version is made, `main` moves to it, it is tagged and merged back into `develop` |

So `git log feature/T-73`, `git show <commit>` or `git diff main..develop` show what each task did, as in any project.
Before a task starts, `develop` (with what you committed there) is merged into its sprint branch, so the task builds on
it. Branches with other names (your own) are never touched, uncommitted files are never overwritten (`develop` and
`main` then wait until the folder is clean), and restarting a sprint removes its feature branches and starts it again
from `develop`. The folder is written by the container's user: to use Git on it from the host, allow it once with
`git config --global --add safe.directory <folder>/source` (or per command: `git -c safe.directory='*' -C
<folder>/source log`).

**Resources** (`app/services/resources.py`; *Resources* in the admin menu, and a *Resources* tab in every project):
what the platform and each project use on this machine, and the actions to free it.
- *System* (admins): the disk (workspace, project files), each instance of the platform with its containers (state,
  CPU, memory, data volumes), the agents' sandboxes, the images (size, the containers and projects that use them) and
  the volumes, plus every project's size and running work. The containers of the **other** instances and the sandboxes
  can be held, resumed, stopped, started, restarted or removed; images no container uses (a technology's environment, a
  sandbox image, an unnamed one) can be removed. The instance that runs the website (control it on the machine), the
  volumes (databases, workspaces) and anything that is not the platform's are never touched.
- *Project*: its folder (repository, releases, documents) and the agents' working copies (one per task, sprint and
  build), its database rows and AI usage (calls, tokens), its running work and sandboxes, and its technology's image.
  Actions: stop its work (analyses, sprint runs, developer agents), stop its sandboxes, clean the working copies of
  finished tasks and old builds, or reset every working copy not in use (Git keeps everything committed).
Docker is read by the executor (`app/execution/resources.py`, `POST /resources` and `/resources/action`, token-protected);
sandboxes carry the labels of their project and instance. API: `GET /resources`,
`POST /resources/containers/{id}/{stop|start|restart|pause|unpause|remove}`, `POST /resources/images/{id}/remove`,
`GET /projects/{id}/resources`, `POST /projects/{id}/resources/{stop_work|stop_sandboxes|clean|reset_worktrees}`.

**Any technology, on demand (stack profiles)** (`app/services/stack_profiles.py`): the platform has no fixed list of
technologies and builds nothing in advance. A *stack profile* describes one technology completely: what the product is
and what each version delivers (an app, a website, a service, a script…), the rules every agent follows, a Dockerfile
for its sandbox, the install command (the **only** step with network), the test command, how to start the app (create
commands and hello-world files with `{{name}}`, `{{idea}}`, `{{package}}`), the build and its artifact, how to run
it, and its limits (e.g. an iOS app needs macOS with Xcode).
1. You choose a ready technology, or describe one (*Another technology*: "Laravel 11 web app with MySQL") or accept the
   idea analysis's suggestion; the **Environment Engineer** agent drafts its profile (`POST /projects/{id}/stacks/draft`).
2. You review and edit it (`PATCH /projects/{id}/stacks/{key}`), then *Approve and build*
   (`POST /projects/{id}/stacks/{key}/build`): only then is the Dockerfile built by the executor (its base image and
   tools are downloaded at that moment), as `ai-team-stack-<key>:<hash>`.
3. The platform proves it: the hello-world app is created and its tests run in the new environment; the profile is
   *ready* (or *failed* with its log, to fix and build again). A changed Dockerfile or command needs a new build.
4. A ready technology can be chosen for any sub-project: its rules go to every agent, the developer's and the Tester's
   tests and each version's build run in its image after its install step, and the first version comes from its
   hello-world files. Later projects with the same technology reuse it.
The executor runs only the configured images and the stacks' own; network is given only to commands that install
dependencies (`composer install`, `npm ci`, `pip install`, `flutter pub get`, `go mod download`, `bundle install`…);
builds accept only `ai-team-stack-*` tags. The technologies this machine already had (Flutter, website, Python) are the
catalog's first entries with their existing environments.

**Claude Code reports back** (`app/services/claude_code.py`): in the 🧑‍💻 panel, *I'm doing it in Claude Code* moves
the card to In progress for `claude-code` (the sprint run's agents leave it; optionally *trust* its result). The
prompt ends with a *Report back* section: after merging `work/T-n` into `develop`, Claude Code writes
`.agent/reports/T-n.json` in the project folder (status done or blocked, summary, files, test command and result, the
commit, knowledge notes). The platform reads reports every 15 seconds (and on *Check now*), with no network or token:
- *done*: the commit must be on `develop` (the reported one, else the latest whose message starts with `T-n:`); a
  change record is made from it and the card goes to code review, so the platform's reviewers and Tester check it like
  any agent's work, or straight to done if you chose to trust it and its tests passed. It is not merged into the sprint
  a second time: the sprint takes `develop` in before its next task, and the next version includes it. Changes
  requested come back to you (the card stays with Claude Code; the next prompt carries the feedback).
- *blocked*: the card goes to human review with the reason.
- no report but a `T-n:` commit on `develop`: the card shows *Claude Code work found* with *Send to review*.
Endpoints: `POST /projects/{id}/tasks/{key}/claude-code/take` `{trust}`, `.../give-back`, `.../review-found`,
`POST /projects/{id}/claude-code/check`.

**Sub-projects and the project folder's layout** (`app/services/layout.py`, `app/services/sub_projects.py`): a
project always has one or more sub-projects, of any kind and technology. It starts **simple**: one sub-project, its
code in `source/`, the context files next to it. Nothing more is created in advance. When a second sub-project is
added (in Code & run, or proposed by the analysis and accepted by you) the folder **expands**, once and automatically
(only when no task is in progress, review or testing):

```
<project>/
├── CLAUDE.md · AGENTS.md · .cursor/rules/   the whole project: overview, map of sub-projects, its knowledge
├── docs/       requirements.md · architecture.md · coding-standards.md · contracts.md (between sub-projects)
├── .agent/     project-context.md · decisions.md · pitfalls.md · current-sprint.md (the whole sprint)
├── analysis/ · releases/
├── <first sub-project>/      its code moved here from source/, with all its history, branches and tags
│   ├── source/               its Git repository
│   ├── docs/                 requirements.md (its stories and tasks) · architecture.md · database-schema.md · coding-standards.md
│   ├── .agent/               project-context.md · decisions.md · pitfalls.md · current-sprint.md (its tasks) · task-handoffs/
│   └── CLAUDE.md · AGENTS.md · .cursor/rules/
└── <next sub-project>/       the same
```

Tools opening a sub-project's folder read its `CLAUDE.md`/`AGENTS.md` and, one folder up, the whole project's. The
project knowledge follows the levels: lines about the first sub-project's code (from its tasks, read from its code,
architecture, database, standards) move to it, product-wide ones stay; an agent receives the whole project's lines, its
own sub-project's lines and every **contract** (what a sub-project offers the others), never another sub-project's
internals. The Solution Architect sees the sub-projects and may propose a new one (`sub_projects`) when a requirement
needs a separate deliverable; when you approve the analysis the proposal appears in Code & run (*Add this
sub-project* / *Dismiss*; `POST /projects/{id}/sub-projects/{name}/accept|dismiss`); adding it moves that
requirement's open tasks that name it.

**Project knowledge** (Code & run tab; `GET/POST /projects/{id}/knowledge`, `PATCH/DELETE .../knowledge/{line}`,
`POST .../knowledge/seed`; `app/services/project_knowledge.py`): what every agent follows beyond its task, owned by
the platform rather than any agent's memory, in five sections: architecture & structure, database, coding
standards, decisions, known pitfalls.
- *Written*: a developer returns up to 5 notes with its change; they are added **only when the task is done** (never
  from rejected or unfinished work). A reviewer that requests changes may give a *rule for future tasks*; it becomes a
  pitfall when it sends the same task back a second time. You add, edit and delete any line; *Read from the code*
  seeds an existing project (its folders and the tables its SQL creates). Lines are applied one at a time by the
  platform (no merge conflicts), duplicates are dropped, and each section keeps at most 40 lines (the oldest agent
  line makes room; yours stay).
- *Read*: developers and the Tester get architecture, standards, decisions and pitfalls, plus the database when the
  task touches data; reviewers get standards, decisions and pitfalls; analysis and planning agents get architecture
  and decisions (newest first, about 9,000 characters at most). Also in the Claude Code prompts.
- *Files* in the project folder, for people and any agent tool: `CLAUDE.md` and the same `AGENTS.md` (Codex, Cursor
  and others), `.cursor/rules/project.mdc`, `docs/architecture.md`, `docs/database-schema.md`,
  `docs/coding-standards.md` (with the technology's rules), `.agent/decisions.md`, `.agent/pitfalls.md`,
  `.agent/current-sprint.md` and `.agent/task-handoffs/T-n.md` (what each done task left for the next).

**Code & run tab** (`GET/PUT /projects/{id}/code`):
- *Technology* (`stack`, per sub-project; `app/services/stacks.py`): what the product is and what it is built with:
  **Mobile app · Flutter (Android)**, **Website · HTML, CSS and JavaScript**, **Service or tool · Python**, or not
  chosen (the agents pick, which can mix languages). Its rules (language, layout, libraries, test command, the packages
  available offline) and your notes go to every agent that analyses, plans, writes, reviews or tests code, and into
  `CLAUDE.md` and the Claude Code prompts; reviewers request changes for code in another language, and where the
  analysis names another platform's library (Room, Kotlin…) the agents use this technology's equivalent.
  *Start the app from the template* (`POST /projects/{id}/code/start-app` `{part, remove}`; Flutter: `flutter create`
  for Android, then `flutter test`, in the sandbox) commits the empty app on `develop` once, removing the chosen
  top-level files written earlier for another technology.
  - **Flutter in the sandbox**: `flutter` and `dart` commands run in `SANDBOX_FLUTTER_IMAGE`
    (`docker build -t ai-team-flutter-sandbox:2 docker/flutter-sandbox`: the Flutter and Android SDKs, the packages
    agents may use, phone features included (mobile_scanner, camera, google_mlkit_text_recognition,
    flutter_tesseract_ocr, geolocator, permission_handler 11, file_picker, share_plus, csv, image), and Gradle's
    Android dependencies, fetched when the image is built). There is no network when it
    runs, so the project's packages are resolved first with `flutter pub get --offline` and tests run with `--no-pub`.
    Its root filesystem is writable (Flutter and Gradle write caches), it gets 3 GB of memory, still no network and no
    capabilities, and every container is thrown away.
  - **Each version is built into the app**: when a version of a part whose technology has a build is ready, its tag
    is checked out in `builds/V-n` and built in the sandbox (`flutter build apk --release`, 4 GB, up to an hour); the
    APK is kept in `releases/<tag>/<project>-<tag>.apk` and downloaded from the version (*📱 Download the app*,
    `GET /versions/{id}/app`); *Build again*: `POST /versions/{id}/build`. The release APK is signed with Flutter's debug
    key: install it on phones to try it; for a store, sign it with your own key.
- *How to run*: prerequisites, setup, run, test, build, deploy, environment variables and notes, for each sub-project.
  *Draft from the code* reads `package.json`, `requirements.txt`/`pyproject.toml`, `pubspec.yaml`, `go.mod`, Maven or
  Gradle files, `composer.json`, Docker files and `.env.example` and fills the empty fields
  (`GET /projects/{id}/code/suggest`). The developer agents and the Tester get it in their context, and every version
  carries it as `HOW-TO-RUN.md`.
- *Where the agents work*: **in Docker** (isolated: a copy in the workspace volume that the sandbox mounts; it takes the
  project folder's `develop` before work starts and every commit, merge and version is pushed back at once; for code
  that needs the sandbox's tools, e.g. mobile apps), or **directly in the project folder** (its repository itself;
  worktrees in `<project folder>/.worktrees/<part>/`, ignored by Git, task branches `feature/T-n`; tests still run in
  the sandbox, mounted on the task's worktree, so the executor gets `SANDBOX_PROJECT_FILES_HOST_PATH`; e.g. websites).
  Switching keeps everything in the project folder and makes the agents' working copies again; it waits until no task
  is in progress, review or testing.
- *Sub-projects*: one part with no folder is the whole workspace. Several parts (e.g. `backend`, `web`, `mobile`) each
  have a folder and their own Git repository in `source/<folder>`, with the same branches and tags; each task works
  in one of them (guessed from its text and type, changed on its card: `PUT /projects/{id}/tasks/{key}/part`). Parts
  can be added until they have code; a part with code cannot be removed or moved.

**A version on its own:** a version holds the previous version, the changes committed by hand on `develop` (not yet in
a version), and the chosen done tasks, plus `HOW-TO-RUN.md`, in every sub-project. *Download* gives its files as a ZIP
(each sub-project in its folder) and *Git bundle* gives it with its history (`git clone <file>.bundle`;
`GET /versions/{id}/bundle`), so it can be shared or deployed elsewhere.

**Custom sprints and phases:** in the Sprints tab, *Create a custom sprint* shows the backlog as a tree (epics →
stories → tasks) with boxes: an epic or story takes all its tasks waiting in the backlog, tasks can be ticked one by
one, and started, planned or done tasks are shown but cannot be chosen; the total points (against the sprint capacity)
and tasks depending on unfinished tasks outside the sprint are shown as you choose. The sprint is approved at once and
its tasks move to Ready (a task whose definition of ready is incomplete stays in the backlog and is reported)
(`POST /projects/{id}/sprints/custom` with `epic_keys`, `story_keys`, `task_keys`). In the Plans tab, *Add a custom
phase* makes a delivery phase from chosen epics, placed last or next, with exit criteria; its sprints are suggested
from the epics' open tasks in dependency order within the sprint capacity. Chosen epics leave the open phases they were
in (a phase left empty is removed); with no approved plan, a plan is made with it
(`POST /projects/{id}/delivery-phases/custom`).

**Requirements search:** the requirements list has a search box (key, title, description) and filters by analysis
status and priority, with a count; they are kept in the address (`?q=&status=&priority=`).

**What Claude Code is doing, in the console:** the bridge runs Claude Code with `--output-format stream-json
--include-partial-messages` and shows its events as readable lines instead of "still working": the model it started
with, its thinking (💭), the answer as it is written (characters so far and the item it is on, e.g. "now at S-12"),
schema checks it asks to fix, rate limits, and the result with the tokens written. A heartbeat appears only after 10 s
without output, and says what it is doing. The model shown for a run is the one that wrote the answer: Claude Code
also uses a small model (Haiku) for its own background steps, which it may list first.

**Export and import a project:** *⤓ Export project* (next to the project's name; project.edit) downloads one ZIP
with all its data (every row of the project: idea, requirements, analyses and agent runs with their attempts,
backlog, plans, sprints, designs, executions, reviews, tests, bugs, history, audit log, console lines, its skills) and
its files (imported codebase, git repository, design files, uploaded assets, deliverables)
(`GET /projects/{id}/export`). *Import a project → Import an exported project* makes a new project from it, here or on
another installation (`POST /projects/import/export-archive`): every id gets a new value (in every column, inside JSON
and in file paths), so a copy can live next to the original; the name and machine name get a number when taken;
members are matched by username; repository credentials are not carried; runs that were working are marked
interrupted. The database version must match.

**System backup and restore (admins):** *Backups* saves every table and every workspace file in one archive in the
workspace's `.backups` folder (`POST /backups`), lists them with their contents, downloads and deletes them. *Restore*
(a saved backup or an uploaded file; you type RESTORE) replaces the whole database and the workspace files with the
backup's (`POST /backups/{name}/restore`, `POST /backups/restore-upload`). It is refused while agents are working or
when the database version differs, and a backup of the current state (`…-before-restore.zip`) is taken first.
Everyone may need to sign in again afterwards.

**Choosing what a re-analysis overrides:** while a re-analysis of an approved requirement waits for approval, *What
approving will change in the backlog* lists every epic, story and task it affects (`GET /workflow-runs/{id}/override-plan`):
the current item with its progress (status, sprint, chosen designs, development, linked inputs; for epics and stories,
their tasks with work) next to the new analysis' version, and a choice for each: matched items *Replace with the new
content* or *Keep the current one*; items no longer in the analysis *Retire it* or *Keep*; new items *Add it* or *Do
not add it*. Items with progress default to keep, and choosing to replace or retire one is highlighted with a warning;
buttons apply the suggested choices, keep everything with progress, or apply the new analysis to everything. *Approve*
sends the choices (`override_choices`; approving elsewhere uses the suggested ones). Items are matched by the same
title, a similar title (half the words shared) or as the only remaining pair, tasks only with tasks of the same type;
anything else is shown as new or removed.

**Skipped agents use their earlier output:** when an agent is skipped (for the project or for one run) and it ran in
an earlier analysis of the same requirement (the latest approved one first, then the latest one), that output is used
as if it had run: the next agents receive it (marked as an earlier output) and it goes into the backlog. Its block
says *Skipped: its output from an earlier analysis is used* with the date, and *Earlier input and output* opens the
run that produced it. With no earlier output, the skipped agent gives an empty output as before.

**Re-analysing an approved requirement:** *Re-analyse (all agents)* runs every agent again on an approved requirement,
with an optional note on what should change (`POST …/requirements/R-n/analyze` with `feedback`). The Product Owner
and Scrum Master see the approved epics, stories and tasks and keep the titles of what stays the same. The approved
backlog stays in force until the new analysis is approved (rejecting it keeps the approved one). On approval the
backlog is overridden in place: epics, stories and tasks that match (same title, otherwise the same order; tasks of
the same type) keep their keys and rows, so designs, linked inputs, sprints and dependencies stay, and get the new
content (texts, priority, criteria, UX spec, test scenarios, estimate); new items are added; items no longer in the
analysis are retired, and their tasks that had not started are cancelled. A matched task that had already started
keeps its status, and the update is recorded in its history. The analysis shows what was updated, added and retired.

**Addresses for every page:** the browser's address bar follows the page, so links can be saved, shared and reloaded,
and Back/Forward move between pages: `/ui/approvals?status=approved`, `/ui/usage?days=7`, `/ui/users?user=<id>`,
`/ui/projects/<id>/<tab>` (idea, requirements, backlog, plans, sprints, members, skills, files),
`…/requirements?req=R-3` (an open requirement), `…/backlog?item=T-7&item_tab=attachments` (a backlog item's dialog and
tab) and `…/backlog?design=T-8&role=ui_designer` (a task's design panel). Opening an address before signing in opens
it after sign-in.

**Pictures you can enlarge:** UI mockups are shown as screenshots: when a UI variant is saved, headless Chromium
(Playwright, in the API image) renders its HTML as a desktop PNG (1280 px) and a mobile PNG (390 px at 2x), with
JavaScript off and every outside request blocked. They are saved with the mockup (`desktop.png`, `mobile.png`), go to
the repository with it, and older mockups get theirs the first time they are shown. Every design picture (UI
screenshots, the UX flow diagram, graphics, backlog thumbnails) opens on click in a viewer: Desktop/Mobile tabs (or
← →), fit to the window or actual size, download, and *Live page* (the sandboxed HTML) for UI mockups. Without
Chromium the live page is shown scaled down instead.

**Attachments linked from other tasks:** any task can use another task's attachments, even without a dependency: a
logo or icons made for one task, a UX spec or a UI mockup. In the task's details dialog (and in its design panel),
*Attachments linked from other tasks* lists the links and offers a picker of the project's other attachments (chosen
first) with a preview and an optional note on how to use it; *Link as input* and *Remove*
(`GET/POST /projects/{id}/tasks/{key}/inputs`, `DELETE …/inputs/{design_asset_id}`). The task's design roles receive
them (graphics with their SVG, UX specs with their text) and are told to build on them, not redraw them. Its developer
gets the files copied into the task's worktree at the source task's path (`assets/design/<T-n>/…`) with the note. A
link whose design was later removed shows as no longer available and is skipped.

**Retry:** a failed or stopped design run has *↻ Retry*: it asks again exactly the same (role, request, models, the
inputs as you edited them, the design being improved) (`POST /design-runs/{id}/retry`); its console says which run it
retries and how that one ended.

**Stop and clear:** a design run in progress has *Stop* (the agent is stopped; a non-interactive agent's process is
killed). A finished, failed or stopped run has *Clear results*: its variants and files are deleted and it leaves the
list, while the run stays in the history and the audit log (`DELETE /design-runs/{id}`). One useless variant can be
removed on its own (`DELETE /design-assets/{id}`). Clearing or removing the design chosen for the task asks first
(`force=true`).

**See and edit the inputs before running:** every request, regeneration and improvement has *Preview inputs*: the
role's fixed instructions and the context it will receive (project, task, story and criteria, your notes, the design
being improved). Edit or add to the context and *Run with these inputs*: the agent receives exactly that
(`POST …/graphics/preview`, `POST /design-assets/{id}/improve/preview`, then `context_override` on the request).

### Graphic Designer: logos, icons, illustrations, animations

An optional agent, turned on per project (*Analysis settings* → *Graphic Designer*, `analysis_options.graphic_designer`).
It never runs on its own:

1. **Suggested:** the Scrum Master marks tasks that need graphics created from scratch (`needs_graphics`), and tasks
   whose text mentions a logo, icon, illustration or animation (also in Arabic) are suggested too: 🎨 in the Backlog.
2. **You ask:** *Design* on a task: kind (logo, icon, icon set, illustration, animation), formats (SVG always; PNG;
   animated GIF), 1-4 variants, notes, and the model.
3. **The agent writes SVG**; it is checked (well-formed, a viewBox, no scripts, event handlers or external links) and
   the platform renders PNG with CairoSVG and an animated GIF from the animation frames with Pillow. Files:
   `/workspace/.design-assets/<project>/<task>/<run>/`.
4. **Regenerate or improve:** *Regenerate with changes* on a finished run asks again with your changes added to the
   notes; *Improve this design* (or *Improve the chosen design*) sends that variant's SVG and your notes to the
   designer, which returns revised versions of it (`POST /design-assets/{id}/improve` with `feedback`, `variants`).
   The new versions wait for your choice; the earlier choice stays until you pick another.
5. **You choose** *Use this design*: one variant per task. When a developer works on the task, the chosen files are
   copied into its worktree at `assets/design/<T-n>/` and the developer is told to use them, not redraw them.

| Endpoint | Purpose |
|---|---|
| `GET /projects/{id}/tasks/{T-n}/graphics` | Suggestion, variants made, the selected one |
| `POST /projects/{id}/tasks/{T-n}/graphics` (`kind`, `formats`, `variants`, `notes`, `models`) | Ask the Graphic Designer |
| `GET /design-assets/{id}/file?format=svg\|png\|gif` | A variant's file (SVG served with a strict Content-Security-Policy) |
| `POST /design-assets/{id}/select` · `/unselect` | Choose (or drop) the variant to use |

## Delivery plans: phases between requirements and sprints

The **Plans** tab sits between Requirements and Sprints. Two agents plan how the analysed requirements are delivered:

| Agent | Receives | Produces |
|---|---|---|
| Requirements Learner | Every analysed (approved) requirement card with its analysis history: rounds, owner feedback, answers, decisions, open questions, links to other requirements, the approved backlog (tasks, points, progress); and what finished phases and sprints delivered | Per requirement: summary, size, readiness, dependencies, risks, lessons from the history; lessons from earlier delivery; shared concerns |
| Delivery Planner | The backlog (epics, stories, tasks with priority, points, status, dependencies), the sprint capacity and the Learner's insights | Ordered phases (PH-n) of epics, each with **suggested sprints**: every open task in one sprint, in dependency order then priority, within the capacity, whole stories together; goal, rationale, exit criteria; deferred epics; risks |

The plan is checked (every requirement placed once or deferred, no unknown keys, dependencies in the same or an
earlier phase) and waits for your decision: approve, request changes (planned again with your comment) or reject.
Once approved, the first open phase is **active**: *Create this sprint* turns a suggested sprint into a sprint proposal, and the Scrum Master starts from the next suggestion when you plan a sprint. **Sprint planning takes its tasks from that phase** (all
approved tasks when the phase has none left in the backlog). A phase is done when every task of its requirements is
done, or when you complete it; the next phase becomes active. **Re-planning** keeps the finished phases, and the
Learner reads their results (tasks done, bugs, sprint velocity), so each next phase is planned with what was learned.

| Endpoint | Purpose |
|---|---|
| `GET /projects/{id}/delivery-plan` | Requirement cards, the current plan with progress, the latest planning run and plan |
| `POST /projects/{id}/delivery-plan/generate` (`models`, `feedback`, `sprint_capacity`) | Run the Learner and the Planner (capacity: the last velocity, else 20) |
| `POST /projects/{id}/delivery-phases/{PH-n}/suggestions/{i}/sprint` | Propose a sprint from a suggestion; approve it like any sprint plan |
| `POST /delivery-runs/{run_id}/resume` | Continue a failed or stopped planning run (optionally another model) |
| `POST /projects/{id}/delivery-phases/{PH-n}/complete` | Mark the active phase done |
| `POST /approvals/{id}/decision` | Decide on a `DELIVERY_PLAN` |

## Sprints and the task board

After a requirement's analysis is approved, its tasks are in the project's backlog. In the **Sprints** tab:

1. **Plan**: set the capacity (story points) and length, pick the model, and ask the Scrum Master. It ranks
   tasks by requirement and story priority, takes each with its unfinished dependencies while they fit, explains
   every task it leaves out and names the risks. The plan is checked (only backlog tasks, within capacity,
   dependencies included, a reason for every exclusion); a wrong plan goes back to the agent once, then fails.
2. **Approve** (`SPRINT_PLAN`): selected tasks that meet the Definition of Ready become *Ready*; request changes
   re-plans with your comment; reject cancels the sprint.
3. **Start** (one active sprint per project) and **complete**: unfinished tasks return to the backlog; the done
   points become the velocity proposed for the next sprint.

Every status change goes through one state machine (`app/services/task_flow.py`), for people now and agents later:

```
ready -> in_progress -> code_review -> ready_for_testing -> testing -> done
            ^               |                                  |
            +--- changes ---+              bug_reported <------+
open task -> blocked (unblock returns it) | human_review | cancelled
```

- **Definition of Ready**: description, acceptance criteria, functional criteria on the story, a UX spec for
  frontend/UX tasks, test scenarios, an approved or active sprint.
- **Start**: an assignee and no unfinished dependencies.
- **Definition of Done**: the task passed code review and `evidence.tests_passed` is true.
- Moves to code review, bug reported, blocked, human review and cancelled need a note. Every move is kept in the
  task history; a story (and its feature) closes when all its tasks are done.
- **Reopen a done task** (on its card, while its sprint is active): back to the developer agent with your note, e.g.
  to redo it in the project's new technology; its failed-round count starts again, and once done again it goes into
  the next version even if an earlier version had it (`decision` `{action: reopen, note}`).
- **Human review: your decision.** A card an agent could not finish (tests still failing, too many failed
  review/test rounds, the agent could not run) shows a *Needs your decision* box with the reason and four choices:
  *Send back to the developer* (your note becomes its instructions; the count of failed rounds starts again),
  *Accept as done* (say why; its committed work, optionally with the developer's last uncommitted attempt, is merged
  into `sprint/SP-n` and the tasks waiting for it can start), *Back to backlog* or *Cancel*. A sprint run waiting for
  a person goes on by itself after the decision, so the sprint can finish and a version can be made.
  `POST /projects/{id}/tasks/{key}/decision` `{action: accept|send_back|backlog|cancel, note, include_latest}`.

| Endpoint | |
|---|---|
| `GET /projects/{id}/sprints` | sprints, backlog candidates, velocity |
| `POST /projects/{id}/sprints/plan` | `{name, capacity_points, length_days, models}` → 202 |
| `GET /sprints/{id}` · `POST /sprints/{id}/replan` · `/start` · `/complete` | |
| `GET /projects/{id}/board?sprint=SP-1` | tasks by column, with `allowed` moves and `blocked_by` |
| `POST /projects/{id}/tasks/T-1/transition` | `{to, note, assignee, evidence}`; 409 illegal move, 422 guard failed |
| `GET /projects/{id}/tasks/T-1/events` | task history |

## Development agents and execution sandboxes

In an active sprint, a ready backend task goes to the **Backend Developer** and a frontend or UX task to the
**Frontend Developer** (card button *Run …*, or *Run agents on ready tasks* for every unblocked one). Testing tasks
wait for the QA agent (phase 6).

1. The project gets a development repository (`/workspace/.dev/<project>/repo`, no remote): a copy of the imported
   code, or a new repository. Each sprint has a branch `sprint/SP-n`; each task a worktree on `task/T-n` from it.
2. The agent receives the task brief, the repository's files, the files its dependencies changed, review or bug
   notes, and a mock server under `mock/` for frontend tasks when the requirement has an approved OpenAPI contract.
3. It answers with whole files, a test command and a commit message. The platform applies the files through
   tools confined to the worktree (no `..`, absolute paths, symlinks out, `.git` or secret files), runs the tests in
   the sandbox, and gives failing output back to the agent (`DEV_MAX_ATTEMPTS`, default 2).
4. Passing: a commit on `task/T-n` whose message carries the task key, and the task moves to *code review* with
   the commit, changed files and test result as evidence. Still failing or an error: the task goes to *human review*
   with the reason. Every run is kept: diff, command log, test output, and the agent's input and output.
5. When the task reaches *done*, its branch is merged into `sprint/SP-n` (a conflict stops the move), so tasks that
   depend on it start from that code. Agents never commit to `main` and never push.

Where the code runs (`EXECUTION_BACKEND`):

| Backend | Runs | Accepts |
|---|---|---|
| `process` (default) | inside the API container: no shell, allow-listed programs, clean environment, CPU/memory/file/time limits | simulated agents on repositories the platform created; refuses real models and imported code |
| `docker` | the executor service starts a container per command: only the task worktree at `/workspace`, no network, all capabilities dropped, read-only root filesystem, unprivileged user, CPU/memory/process/time limits | everything |

Commands run in `SANDBOX_IMAGE` (default `python:3.12-slim`); `node`, `npm`, `npx`, `pnpm` and `yarn` run in
`SANDBOX_NODE_IMAGE` (default `node:26-slim`). `python -m unittest discover -s tests -t .` is run without `-t` when
`tests/` has no `__init__.py` (it could not start otherwise).

To enable Docker: set `EXECUTOR_TOKEN` and `DOCKER_GID` in `.env`, then
`docker compose -f docker-compose.yml -f docker-compose.executor.yml up -d`. Only the executor mounts the Docker
socket (equivalent to root on the host); it publishes no port and accepts only authenticated requests from the API.

| Endpoint | |
|---|---|
| `POST /projects/{id}/tasks/T-1/run-agent` | `{models}` → 202 execution |
| `POST /sprints/{id}/run-agents` | started tasks and why the others were skipped |
| `GET /projects/{id}/tasks/T-1/executions` · `GET /executions/{id}` | summary; the second adds diff, test output, command log |
| `GET /execution/settings` | backend, attempts, timeout |

## Review, independent testing and the rework loop

With `AUTO_QUALITY=true` (default) every developer-agent change that passes its own tests goes on by itself:

1. **Code Reviewer** and **Security Reviewer** read the diff and the changed files against the task brief. Findings
   have a severity (critical, high, medium, low, info), file and line, and a suggestion. A critical or high finding
   sends the task back to *in progress* and the developer agent gets the findings; otherwise *ready for testing*.
2. **Tester** gets the original acceptance criteria and test scenarios and the code under test, never the
   developer's summary or tests. It writes tests under `qa/` (developers cannot write there), maps each test to a
   scenario and a severity, and the tests run in the sandbox.
3. Passing: the task is *done* with the test run as evidence, and its branch merges into the sprint branch.
   Failing: a bug **B-n** (steps from the scenario, expected, actual output, severity) is opened, the task is
   *bug reported*, then back to the developer agent with the bug. After the fix the **same** tests are re-run.
   The same failure again updates the open bug instead of filing a duplicate; passing closes it.
4. After `QA_MAX_FAILED_ROUNDS` (default 3) rounds sent back by a reviewer or the Tester, the task goes to
   *human review* instead.

Manual triggers and views: `POST /projects/{id}/tasks/T-1/review` (task in code review),
`POST /projects/{id}/tasks/T-1/test` (ready for testing), `GET /projects/{id}/tasks/T-1/quality` (reviews,
test runs, bugs, rounds), `GET /projects/{id}/bugs?status=open`. On the board each card shows the review and test
results, its bugs and the rework count; **Quality** opens the details.

## Releases: pull request, CI and merge with two approvals

A sprint with done tasks can be released from the **Releases** card of the Sprints tab
(`POST /sprints/{id}/release`, body `{target, repository_url, credential_id, base_branch, create_issues}`):

1. **Prepare.** The **DevOps Engineer** adds or checks the `Dockerfile` (non-root user, no secrets, no ADD from URLs)
   and `.github/workflows/*.yml` (`permissions: contents: read`, no `pull_request_target`, runs the tasks' tests).
   Every task's test command (developer and Tester) runs on `sprint/SP-n`, the change is scanned for secrets (GitHub,
   AWS, Slack and API tokens, private keys, hard-coded passwords) and release notes are written. Any failure stops
   here (`checks_failed`); otherwise a **RELEASE** approval is requested.
2. **Approve the release.** `sprint/SP-n` is pushed to `ai-team/sp-n` (never the base branch), one issue per story is
   created if asked, and a pull request is opened with the notes (`Closes #n`).
3. **CI.** The pull request's check runs and statuses are read every `RELEASE_POLL_SECONDS` for
   `RELEASE_POLL_MINUTES`, or on demand (`POST /releases/{id}/refresh-checks`). All green: a **MERGE** approval.
   A red check: `ci_failed` until it is re-run green.
4. **Approve the merge.** The checks are read again; only if they are still green is the pull request merged through
   the GitHub API.

| Target | Remote | Needs |
|---|---|---|
| `simulation` (default) | the development repository itself: `ai-team/sp-n` branch, merge into the local base branch | nothing; nothing leaves the machine |
| `github` | `https://github.com/<owner>/<repo>` | a stored GitHub credential (token with contents, pull requests and, for issues, issues write access). The repository must share history with the project: import it first, or use an empty repository |

`GET /projects/{id}/releases` and `GET /releases/{id}` show the steps, checks, notes, pull request and pending approval.
The token is decrypted only to call GitHub and push; it never appears in URLs, process arguments, logs or the audit log.

## UX across the cycle: review of built screens and requirement changes

**UX review of built screens.** For frontend and UX tasks the review stage adds a third reviewer, the
**UX Reviewer**, next to the code and security reviewers. It receives the story's UX specification and UX criteria,
the changed UI files, and:

- an **automated check** (`app/ux/checker.py`, no browser needed): `<html lang>` and `dir="rtl"` for Arabic, title,
  viewport, image alt text, labels and accessible names of fields, buttons and links, heading order, duplicate ids,
  positive tabindex, contrast of inline colours (4.5:1), announced status messages when the spec has states, and the
  spec's microcopy. Each violation has a severity, the WCAG criterion, file and line. A high violation blocks: the
  reviewer cannot approve while one is open unless it explains it;
- **screenshots** (desktop 1280 px and mobile 390 px), taken in the Docker sandbox with a browser image: set
  `EXECUTION_BACKEND=docker`, `UX_SCREENSHOT_IMAGE` and allow that image in the executor with
  `SANDBOX_EXTRA_IMAGES` (a Playwright image; its Python package is used when present, else Chromium's own
  headless screenshot). Pages open without network; the images are kept outside the repository and are sent to the
  UX Reviewer and shown in the task's Quality panel.

**Requirement changes.** `PATCH /projects/{id}/requirements/R-n` edits a requirement. If its analysis was approved,
the change is recorded with its **UX impact** from the knowledge graph: the requirement's own stories (their UX
specs become *needs review*), stories in other requirements that share a concept or a relation, and the frontend/UX
tasks to revisit (already built, or to re-check before building). Then either **Re-analyse the UX**
(`POST /requirement-changes/{id}/reanalyze-ux`): the UX Designer revises the affected stories' specs, you compare
now/proposed and approve (`UX_UPDATE`; the previous spec is kept in the spec's history, UX criteria are replaced), or
**No UX impact** (`POST /requirement-changes/{id}/dismiss`). Both are in the requirement view.

## Local models (Ollama)

Ollama runs through its native API (`/api/chat`) with the agent's output schema as a JSON-schema `format` (references
inlined) and an explicit context window, `LLM_LOCAL_NUM_CTX` (default 16384 tokens; more needs more memory), and
`LLM_LOCAL_TEMPERATURE` (default 0.2). Ollama's own default window is a few thousand tokens and it cuts longer prompts
silently, so the platform refuses a call whose context would not fit (with room for the answer) and treats a call that
filled the whole window as cut. Install Ollama, pull a model (`ollama pull <model>`), set `LLM_LOCAL_MODEL`, and the
model appears under *Local models (Ollama)* in the model chooser. Without a GPU, prefer small models.

## Simulation failure scenarios

**Settings → Simulation failure scenarios** (admins) makes simulated agents fail on purpose, as a percentage per
scenario, to watch each recovery path in the UI. Each scenario fails only the first attempt of what it targets:

| Scenario | What happens | Recovery you will see |
|---|---|---|
| Invalid agent output | an agent's first answer does not match its schema | the runner's repair attempt |
| Agent refusal | an agent declines | the step fails; resume the run |
| Developer's tests fail | the developer's own tests fail first | the developer gets the output and fixes the code |
| Security finding in review | the developer adds an `eval()` | the Security Reviewer sends the change back |
| Bug found by the Tester | the developer misses an acceptance criterion | the Tester opens a bug, the developer fixes it, the retest passes |

`GET/PUT /simulation/scenarios`; keep them at 0% for normal use. **Settings → Models and agents** shows every model type,
whether it is usable now and how to make it usable (`GET /models/status`).

## Non-interactive agents (Claude Code, Gemini CLI, Cursor Agent)

Besides simulation, the Claude API and Ollama, any agent can run on an **agent CLI in non-interactive mode** on your own
machine, with your own sign-in (for Claude Code: your Claude plan and its usage limits). The model chooser groups the
choices by type — *Simulation*, *Non-interactive agents*, *Local models (Ollama)*, *Claude API* — and shows what is not
available disabled, with the reason. Choose one for all agents or per agent, in every phase that runs agents.

The CLIs and their sign-ins are on your machine, not in the API container, so a small **agent bridge** runs them:

```bash
tools/agent-bridge.sh
```

The first run generates `AGENT_BRIDGE_TOKEN` in `.env`; restart the API once so it reads it
(`docker compose up -d --force-recreate api`). `tools/agent-bridge.sh status` lists the installed CLIs.

| Agent | Command the bridge runs | Output |
|---|---|---|
| Claude Code | `claude -p --output-format json --tools "" --no-session-persistence --strict-mcp-config --system-prompt <agent instructions> --json-schema <output schema> [--model opus/sonnet/haiku]`, context on stdin | `structured_output`, checked against the schema by Claude Code |
| Gemini CLI | `gemini -p ... -o json`, instructions, context and schema on stdin | JSON extracted from the answer |
| Cursor Agent | `cursor-agent -p --output-format json`, instructions in `TASK.md` | JSON extracted from the answer |

Every answer is validated by the platform; a wrong answer gets one repair attempt (as with every provider), and if
Claude Code's own structured-output retries run out, its text answer is still checked and repaired. Safety: commands
come only from these presets (the platform never sends a command line), each call runs in a fresh empty folder that is
removed afterwards, Claude Code has no tools and saves no session, there is a time limit
(`AGENT_CLI_TIMEOUT_SECONDS`), at most `AGENT_BRIDGE_CONCURRENCY` calls run at once, and the bridge needs the token and
answers only loopback and private-network clients. Nothing runs with `--dangerously-skip-permissions`. Developer agents
on these CLIs generate code like a real model, so their code runs only in the Docker sandbox.

Defaults without choosing in the UI: `LLM_DEFAULT_MODE=agent` (every agent on `AGENT_CLI_DEFAULT`, e.g. `claude`), or
`AGENT_CLI_AGENTS=product_owner,ux_designer` (those agents on the CLI, the rest as `LLM_DEFAULT_MODE` says).

From a shell, the same code runs one call:

```bash
cat requirements.md | tools/agent-at.sh --agent claude --model sonnet "Analyse these requirements"
```

(`--project <folder>` to run in a folder, `--system <file>`, `--schema <file>`; prints the JSON result.)

## Users, roles and permissions

Users live in the database. The first admin is created from `ADMIN_USERNAME` / `ADMIN_PASSWORD` when there are no
users yet; after that, admins manage everyone from **Users** in the sidebar.

- **User types.** *Admin*: manages users, roles, settings and credentials, and sees and does everything in every
  project. *Member*: sees only the projects they belong to, with the permissions of their role there; may create
  projects if allowed (whoever creates a project becomes its owner).
- **Roles** are sets of permissions on a project. Built in: **owner** (everything), **manager** (everything except
  members and release approval), **analyst** (requirements, running agents, approving analyses), **developer**
  (running agents, moving tasks), **viewer** (read only). Admins add custom roles in **Roles and permissions**.
- **Permissions**: `project.view`, `project.edit`, `members.manage`, `requirements.edit`, `agents.run`,
  `approvals.decide`, `sprints.manage`, `tasks.move`, `releases.manage`, `releases.approve`, `skills.manage`.
  RELEASE and MERGE approvals need `releases.approve`; the other approvals need `approvals.decide`.
- **Members** tab of a project: add users with a role, change roles, remove members, and see what each role can do.

Rules: every API route has an entry in one access table (`app/core/access.py`); a route without one is refused
for members, and a test checks the table covers every route. Without `project.view` a project answers 404, so its
existence is not revealed. Nobody can grant a role with permissions they do not have, change or remove a member
with more permissions, remove the last owner of a project or demote the last active admin. Passwords: at least 10
characters, not containing the username, stored as scrypt hashes. Deactivating a user or changing a password signs
out that user's other sessions. Dashboard, approvals inbox, activity, live stream and usage show only the projects a
user can see; the inbox decides only where the role allows. The UI hides actions the role does not allow, and the
API refuses them anyway.

| Endpoint | Who |
|---|---|
| `GET/POST /users`, `GET/PATCH /users/{id}`, `POST /users/{id}/password` | admin |
| `GET /users/directory?q=` | signed-in users (username and name only, to add members) |
| `GET /roles`, `GET /permissions` · `POST/PATCH/DELETE /roles/{key}` | signed-in users · admin (custom roles only) |
| `GET/POST /projects/{id}/members`, `PATCH/DELETE /projects/{id}/members/{user_id}` | `project.view` · `members.manage` |
| `GET /projects/{id}/access` | the caller's role and permissions on the project |
| `GET /auth/me`, `POST /auth/password` | yourself |

## Dashboard

The sidebar of `/ui` opens the dashboard views next to the projects:

| View | Shows | API |
|---|---|---|
| **Dashboard** | approvals waiting, agents working now, tasks needing a person, runs and tokens of the last 7 days; per project: idea, requirements, active sprint progress, open tasks, bugs, last activity | `GET /dashboard` |
| **Approvals** | every pending approval across projects (idea, analysis, sprint plan, release, merge, UX revision) with a summary; approve, request changes or reject in place, or open it to review; decided ones by status. The sidebar badge counts what waits | `GET /approvals?status=` |
| **Activity** | a live feed of actions and agent runs (model, tokens, a link to the run's input and output), filterable by project | `GET /activity`, `GET /events/stream` (server-sent events, read with `fetch` so the token stays in the header) |
| **Usage and cost** | agent runs, failures, tokens, average time and cost by agent, model, kind of work, project and day; simulated runs show estimated tokens at no cost. Cost needs `MODEL_PRICES`, e.g. `{"claude-opus-5-5": [5, 25]}` in USD per million input/output tokens | `GET /usage?days=&project_id=` |
| **Import a project** | Git (with a stored credential) or ZIP, with progress | the import endpoints |
| **Settings** | effective configuration without secrets, and repository credentials (add, delete) | `GET /settings/effective` |

On the board, **Details** opens a task's page: description, criteria, story, dependencies, history, agent work and
quality (`GET /projects/{id}/tasks/T-n/details`).

### End-to-end browser tests

```bash
python3 tests/e2e/run_e2e.py
```

Needs Docker, Python 3 with `websocket-client`, and a browser image (`E2E_BROWSER_IMAGE`, default
`mcr.microsoft.com/playwright/python:v1.65.3-noble`; only its Chromium is used). It creates a separate database
(`<POSTGRES_DB>_e2e`), starts a second API on port 8001 in the api container (simulation, a generated password), and
drives headless Chromium in a throwaway container through the DevTools protocol. It never touches your data. 13
flows: sign in, project with a brief, idea and requirement analyses approved, sprint approved from the approvals
inbox, agents until done, task details, release with both approvals, live activity, usage, ZIP import, settings
without secrets, Arabic layout. Failed flows leave a screenshot and the page text in `tests/e2e/artifacts/`.

## Import an existing codebase and continue development

A project can start from an existing Git repository or a ZIP source archive. Imported files are stored in the persistent `project_workspaces` Docker volume. The API inventories source files and detects common languages; it does **not** execute imported code, install dependencies, or run build scripts.

### How imports run

Imports run as background jobs. The import endpoints return `202 Accepted` with the new project
(`import_status: "queued"`) immediately; poll the status endpoint until it is `ready` or `failed`:

```bash
curl -H "$AUTH" http://localhost:8000/api/v1/projects/<PROJECT_UUID>/import-status
```

| Field | Values |
|---|---|
| `import_status` | `queued` → `importing` → `ready` or `failed` |
| `import_stage` | `queued`, `cloning` / `extracting`, `scanning`, `done`, `failed` |
| `import_progress` | 0–100 (ZIP extraction reports per-file progress; Git reports per stage) |
| `import_error` | Human-readable reason when `failed` |

At most `IMPORT_MAX_CONCURRENT` imports (default 2) run at once; others wait in the queue.
If the API restarts during an import, that import is marked `failed` on startup and can be retried.

### Import a Git repository

Only HTTPS repositories hosted on GitHub, GitLab, or Bitbucket are accepted.

```bash
curl -X POST http://localhost:8000/api/v1/projects/import/repository -H "$AUTH" \
  -H 'Content-Type: application/json' \
  -d '{"repository_url":"https://github.com/owner/repository.git","branch":"main","name":"Existing Product"}'
```

Omit `branch` to use the repository's default branch.

### Private repositories

1. Set `CREDENTIALS_ENCRYPTION_KEY` in `.env` (see `.env.example`) and restart the API.
   Keep this key: if it changes, stored tokens can no longer be decrypted.
2. Create a read-only access token on the host:
   - GitHub: fine-grained personal access token with **Contents: Read-only** on the repository.
   - GitLab: project or personal access token with the `read_repository` scope.
   - Bitbucket: repository access token with **Repositories: Read**.
3. Store it once and use its `id` when importing:

```bash
curl -X POST http://localhost:8000/api/v1/credentials -H "$AUTH" \
  -H 'Content-Type: application/json' \
  -d '{"name":"GitHub read-only","host":"github.com","token":"<TOKEN>"}'

curl -X POST http://localhost:8000/api/v1/projects/import/repository -H "$AUTH" \
  -H 'Content-Type: application/json' \
  -d '{"repository_url":"https://github.com/owner/private-repo","credential_id":"<CREDENTIAL_UUID>"}'
```

Tokens are encrypted at rest and never returned by the API (only the last 4 characters, as
`token_hint`). Git receives the token through environment-based configuration, so it does not
appear in the clone URL, process arguments, `.git/config`, logs, or the audit log.
The credential host must match the repository host. Deleting a credential detaches it from projects.

### Retry a failed Git import

```bash
curl -X POST http://localhost:8000/api/v1/projects/<PROJECT_UUID>/import/retry -H "$AUTH" \
  -H 'Content-Type: application/json' -d '{"credential_id":"<CREDENTIAL_UUID>"}'
```

The body is optional; pass `credential_id` to attach or replace the credential before retrying.
ZIP imports cannot be retried; upload the archive again.

### Import a ZIP archive

```bash
curl -X POST http://localhost:8000/api/v1/projects/import/archive -H "$AUTH" \
  -F 'name=Existing Product' \
  -F 'description=Imported source code' \
  -F 'file=@/path/to/project.zip'
```

The upload is streamed to disk and limited by `IMPORT_MAX_ARCHIVE_MB` (default 250 MB). Extraction is
limited to 20,000 files and 1 GB. The whole archive is checked before anything is extracted: unsafe
paths, symlinks, and special files fail the import.

### Inspect project context and refresh Git source

```bash
curl -H "$AUTH" http://localhost:8000/api/v1/projects/<PROJECT_UUID>/context
curl -X POST -H "$AUTH" http://localhost:8000/api/v1/projects/<PROJECT_UUID>/refresh
```

`context` returns the README excerpt, detected languages, file count, and up to 500 relative file paths. `refresh` performs a fast-forward-only Git pull (using the project's credential, if any) and refuses to overwrite local uncommitted changes.

### Continue development with agents

The imported workspace and context endpoint establish the source-code foundation for future agents. In the next agent-workflow phase, the Product Owner / Architect / Developer / Tester agents will use this context to:
1. Understand the existing architecture and technology stack.
2. Identify incomplete features, technical debt, and bugs.
3. Propose a prioritized backlog without replacing the current implementation.
4. Ask for human approval before making code changes.
5. Implement approved tasks in isolated branches/worktrees, then run tests and prepare a pull request.

**Current boundary:** importing, storing, refreshing, and inspecting source code are implemented; requirements for an imported project are analysed with its context, and their tasks can be planned into sprints. Developer agents edit and test imported code only in the Docker sandbox (see Development agents). Releases reach GitHub through a pull request (see Releases). Autonomous analysis of the imported code is not implemented yet. Imported code is treated as untrusted data and is never executed inside the API container.
