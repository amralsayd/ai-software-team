# أوامر التشغيل والـ Prompts لتنفيذ كل مرحلة

الاستخدام: انسخ الـ Prompt كما هو إلى وكيل برمجة (Claude Code أو غيره) داخل مجلد المشروع. كل Prompt مكتوب بالإنجليزية لأنه موجه لوكيل برمجة، وينتهي بشروط تحقق يجب أن تنجح قبل اعتبار المرحلة منتهية.

## أوامر تشغيل مشتركة

```bash
cp .env.example .env
```

```bash
docker compose up --build -d
```

```bash
docker compose ps
```

```bash
docker compose logs -f api
```

```bash
curl -s http://localhost:8000/health
```

```bash
docker compose exec api alembic upgrade head
```

```bash
docker compose exec api pytest -q
```

```bash
docker compose --profile ollama up -d
```

## Prompt المرحلة 0 — التحقق من الأساس

```text
You are working in the ai-software-team monorepo (FastAPI + PostgreSQL + Alembic + Docker Compose).
Goal: make the existing Foundation actually run and pass tests.
1. Read README.md, docker-compose.yml, apps/api, infrastructure/migrations.
2. Run `docker compose up --build -d`; fix any build/startup errors.
3. Make pytest run inside the api container against a real PostgreSQL test database
   (add psycopg to requirements if missing; add a pytest fixture that creates/drops a test DB).
4. Ensure `alembic downgrade base && alembic upgrade head` works.
5. Make the GitHub Actions workflow start a postgres service and run the same tests.
Do not add new features. Report every file you changed and why.
Done when: /health and /ready return 200, pytest is green locally and in CI.
```

## Prompt المرحلة 1 — إغلاق فجوات الأساس

```text
Add to the API:
1. Authentication: single-admin JWT login (credentials from .env), with a roles column
   ready for admin/owner/viewer. Protect every /api/v1 route except /health and /ready.
2. audit_logs: write a row for every create/update/archive/approval decision
   (actor, action, entity, entity_id, before, after, timestamp).
3. Enforce project scoping: every query on project-owned tables filters by project_id;
   archived projects reject writes with 409.
Add tests: unauthenticated request -> 401; cross-project isolation; archived project write -> 409;
audit row created on update. Do not change existing endpoint contracts except adding auth.
```

## Prompt المرحلة 1.2 — تأمين الاستيراد

```text
Harden the existing-project import feature:
1. ZIP: reject entries with absolute paths, `..`, or symlinks; cap total uncompressed size,
   file count, and compression ratio (configurable in settings).
2. Git: support private GitHub repos via a token stored encrypted in DB (never logged, never
   returned by the API). Use shallow clone. Reject non-https and file:// URLs.
3. Context extraction: ignore .git, node_modules, vendor, dist, build, .env*, *.pem, *.key.
4. Run import as a background job with status (queued/running/succeeded/failed) and progress.
Tests: zip-slip archive rejected; zip bomb rejected; secrets files absent from context;
invalid token -> clear error; job status transitions.
```

## Prompt المرحلة 2 — نواة التحليل

منفذة. للتشغيل الحقيقي:

```bash
export ANTHROPIC_API_KEY=<your key>
```

```bash
docker compose up -d --force-recreate api
```

ثم أنشئ مشروعاً ومتطلباً وشغّل `POST /projects/{id}/requirements/R-1/analyze` كما في README.

## المرحلة 3 — UX عبر دورة التطوير

منفذة. مراجع UX يعمل وحده لمهام الواجهة بعد نجاح المطور. لتعديل متطلب ورؤية أثره:

```bash
curl -X PATCH -H "$AUTH" -H 'Content-Type: application/json' http://localhost:8000/api/v1/projects/<PROJECT_UUID>/requirements/R-1 -d '{"description":"..."}'
```

## Prompt المرحلة 4 — الـ Sprint وآلة حالات المهمة

منفذة (commit `e4cb956`). للتجربة: اعتمد تحليل متطلب، ثم افتح تبويب Sprints في `/ui`، أو عبر الـ API:

```bash
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' http://localhost:8000/api/v1/projects/<PROJECT_UUID>/sprints/plan -d '{"capacity_points":20}'
```

```bash
curl -H "$AUTH" http://localhost:8000/api/v1/projects/<PROJECT_UUID>/board
```

```bash
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' http://localhost:8000/api/v1/projects/<PROJECT_UUID>/tasks/T-1/transition -d '{"to":"in_progress","assignee":"backend_developer"}'
```

## Prompt المرحلة 5 — مساحات التنفيذ ووكلاء التطوير

منفذة. للتجربة: ابدأ Sprint، ثم "Run agents on ready tasks" في اللوحة، أو:

```bash
curl -X POST -H "$AUTH" http://localhost:8000/api/v1/projects/<PROJECT_UUID>/tasks/T-1/run-agent
```

لتفعيل حاوية Docker المعزولة (ضع `EXECUTOR_TOKEN` و `DOCKER_GID` في `.env` أولاً):

```bash
docker compose -f docker-compose.yml -f docker-compose.executor.yml up -d
```

## Prompt المرحلة 6 — الجودة وإعادة العمل

منفذة. تعمل وحدها بعد نجاح المطور. للتشغيل اليدوي:

```bash
curl -X POST -H "$AUTH" http://localhost:8000/api/v1/projects/<PROJECT_UUID>/tasks/T-1/review
```

```bash
curl -H "$AUTH" "http://localhost:8000/api/v1/projects/<PROJECT_UUID>/bugs?status=open"
```

## Prompt المرحلة 7 — GitHub والإصدار

منفذة. للتجربة بالمحاكاة: بطاقة "الإصدارات" في تبويب Sprints، أو:

```bash
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' http://localhost:8000/api/v1/sprints/<SPRINT_UUID>/release -d '{"target":"simulation"}'
```

لإصدار حقيقي على GitHub: خزّن توكن GitHub عبر `/credentials`، ثم استخدم `"target":"github"` مع رابط المستودع ومعرّف بيانات الدخول. لا شيء يُرفع قبل اعتمادك.

## المرحلة 8 — لوحة التحكم

منفذة بتوسيع `/ui`. لتشغيل اختبارات المتصفح الشاملة (لا تمس بياناتك):

```bash
python3 tests/e2e/run_e2e.py
```

## Prompt المرحلة 10 — أنواع النماذج وشجرة الاختيار

```text
Add a fourth way to run any agent, next to the Claude API, Ollama and simulation: a non-interactive agent CLI
(Claude Code `claude -p`, Gemini CLI `gemini -p`, Cursor Agent `cursor-agent -p`) running on the user's machine with
the user's own sign-in.
1. Agent bridge: a stdlib-only Python service on the host (the CLIs and their sign-ins are not in the API container).
   Token auth; builds commands only from known presets (never a command string from the API); runs each call in a
   fresh empty temp directory; timeout, output cap, concurrency limit. Claude Code preset:
   claude -p --output-format json --tools "" --no-session-persistence --system-prompt <s> --json-schema <schema>
   [--model <m>], prompt on stdin; read `structured_output`, `usage`, `total_cost_usd`, `duration_ms`.
2. Provider "agent_cli" in app/llm: same LLMResult contract, repair loop, agent history and usage report.
3. Ollama: native /api/chat with options.num_ctx and a JSON-schema `format`; list installed models.
4. Mixing: choose per run or per agent; installation default can keep simulation for the rest.
5. UI selection tree: type -> provider/tool -> model -> options, only what is available, with the reason otherwise.
6. Simulation failure scenarios (invalid output, refusal, failing tests, bugs, review findings).
Tests: fake CLI and fake Ollama server (no subscription use); bridge refuses missing token and unknown presets.
```

## Prompt المراجعة بعد كل مرحلة

```text
Review the changes of this phase against docs/planning/03-implementation-roadmap.md:
list each verification item as pass/fail with evidence (command + output),
list deviations from docs/planning/02-BRD.md, and list any security concern. Do not fix; report only.
```
