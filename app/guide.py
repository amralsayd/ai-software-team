"""How the base project (ai-software-team) works for its projects.

The guide is assembled from the running system (agents, their output fields, default models and skills,
deliverable types), plus the explanatory text below, so it stays in step with what the system really does.
"""
from sqlalchemy.orm import Session

from app.agents.deliverable_specs import DELIVERABLE_AGENTS
from app.agents.inception_specs import INCEPTION_PIPELINE
from app.agents.skill_specs import SKILL_IMPROVER
from app.agents.specs import PIPELINE
from app.deliverables.registry import ORDER, TYPES, UNAVAILABLE
from app.llm.catalog import default_choice
from app.services import skills as skill_service

GETTING_STARTED = [
    {"title": "Create a project with its brief",
     "text": "A project is the internal product you are building. Describe the idea, the problem, the users, goals, "
             "examples, constraints and success metrics; add benchmark links and images (mockups, sketches, "
             "screenshots). The richer the brief, the better every agent works. You can also import an existing "
             "codebase (Git or ZIP).",
     "where": "UI: Projects → New project. API: POST /projects, POST /projects/{id}/assets, POST /projects/import/..."},
    {"title": "Analyse the idea",
     "text": "Before any requirement, three agents assess the idea, look for similar ideas (known products, your "
             "benchmarks, and other projects on this platform) and recommend proceed, refine or reconsider. When you "
             "approve, the proposed features become the project's first requirements.",
     "where": "UI: Idea tab → Analyse the idea. API: POST /projects/{id}/inception/analyze"},
    {"title": "Add a requirement (task)",
     "text": "Describe what you need in plain language: who it is for, what they must be able to do, and any rule you "
             "already know. Each requirement gets a permanent key (R-1, R-2, ...).",
     "where": "UI: Requirements → New requirement. API: POST /projects/{id}/requirements"},
    {"title": "Choose models (optional)",
     "text": "Pick one model for all agents or a different one per agent, with an effort level. In simulation mode the "
             "agents are simulated, so you can try everything without cost.",
     "where": "UI: Analyse with the agent team → Choose a model per agent. API: GET /llm/models"},
    {"title": "Analyse",
     "text": "Six specialist agents analyse the requirement one after another. Watch each one work, see which model "
             "and skills it used, and open its exact input and output.",
     "where": "UI: Analyse. API: POST /projects/{id}/requirements/{R-n}/analyze, GET /workflow-runs/{id}"},
    {"title": "Review and decide",
     "text": "Read the analysis report and the draft backlog. Approve it, request changes with a comment (the agents "
             "re-analyse with your comment), or reject it.",
     "where": "UI: Your decision. API: POST /approvals/{id}/decision"},
    {"title": "Export deliverables",
     "text": "Generate the files the task needs: OpenAPI and Swagger, Postman collection, integration guide, HTML "
             "prototype, screen flows, diagrams, Excel workbook. The system recommends the ones that fit.",
     "where": "UI: Deliverables. API: POST /projects/{id}/requirements/{R-n}/deliverables"},
    {"title": "Hand tasks to development",
     "text": "Every task has a brief with its full trace: why it exists, criteria, UX spec, API, tests, dependencies "
             "and who analysed each part. These briefs drive the development stages.",
     "where": "UI: Tasks → Brief. API: GET /projects/{id}/tasks/{T-n}/brief"},
]

# What each stage of the task lifecycle does; status says whether the base project runs it today.
STAGES = [
    {"key": "inception", "title": "Idea analysis", "status": "available",
     "text": "The project idea is assessed, compared with similar ideas and turned into a product direction and the "
             "first requirements. Requirement analysis starts only after you approve the idea (or skip this stage)."},
    {"key": "intake", "title": "Intake", "status": "available",
     "text": "The requirement is stored with a permanent key, linked to the project and its imported codebase. "
             "Editing it after its analysis was approved records the change and its UX impact through the knowledge "
             "graph (its stories, related stories sharing concepts or relations, screens to revisit); the UX Designer "
             "can then revise the affected UX specifications, which change only after your approval."},
    {"key": "analysis", "title": "Analysis by the agent team", "status": "available",
     "text": "Product, business, UX, architecture, QA and planning agents turn the requirement into a validated, "
             "linked draft backlog. Each agent sees the work of the agents before it."},
    {"key": "approval", "title": "Human approval", "status": "available",
     "text": "Nothing moves forward without you. Your comments are also feedback that improves the agents' skills."},
    {"key": "deliverables", "title": "Deliverables", "status": "available",
     "text": "Specs, collections, guides, prototypes, diagrams and workbooks generated from the approved analysis."},
    {"key": "sprint", "title": "Sprint planning and the task board", "status": "available",
     "text": "The Scrum Master proposes a sprint from approved tasks by priority, dependencies and capacity, and explains "
             "what it leaves out. After your approval the tasks become Ready and move on the board through a state "
             "machine: Ready, In progress, Code review, Ready for testing, Testing, Done. A task cannot start while its "
             "dependencies are unfinished (Definition of Ready) and cannot be Done without a passed review and passing "
             "tests (Definition of Done). Every move is recorded in the task's history."},
    {"key": "development", "title": "Development", "status": "available",
     "text": "Backend and frontend developer agents implement each task of the active sprint in its own Git worktree "
             "and branch (task/T-n), following its brief, with tests. The tests run in a sandbox; failures go back to "
             "the agent, then to a human. A passing change is committed and the task moves to code review. Agents "
             "cannot write outside the task, commit to main or push. When the task is done its branch is merged into "
             "the sprint branch, so dependent tasks build on it. Frontend tasks get a mock server from the approved "
             "API contract."},
    {"key": "review_test", "title": "Review and testing", "status": "available",
     "text": "After a developer agent's change passes its own tests, the Code Reviewer and the Security Reviewer check "
             "the diff, and for frontend and UX tasks the UX Reviewer checks the built screens against the story's UX "
             "specification with an automated WCAG check (and desktop and mobile screenshots in the Docker sandbox); "
             "a critical or high finding sends it back to the developer. Then the Tester, who sees the "
             "original acceptance criteria and test scenarios but not the developer's summary or tests, writes "
             "independent tests under qa/ (developers cannot change them) and runs them. A failure opens a bug (B-n) "
             "with steps, expected and actual results and returns the task to the developer; the same tests are re-run "
             "after the fix. After three failed rounds the task goes to a person. Passing tests mark the task done."},
    {"key": "release", "title": "Release", "status": "available",
     "text": "When a sprint has done tasks, the DevOps Engineer adds or checks the Dockerfile and the CI workflow, every "
             "task's tests run on the sprint branch and the change is scanned for secrets. You approve the release: the "
             "sprint branch is pushed to an ai-team/ branch (never the base branch) and a pull request is opened with "
             "release notes (and optionally one issue per story). When the pull request's CI checks are green you "
             "approve the merge; the checks are read again right before merging. In simulation the local repository "
             "plays GitHub and nothing leaves the machine."},
]

# Plain-language effect of each agent on the task, for the guide.
IMPACT = {
    "idea_analyst": {"stage": "inception", "receives": "The project brief, links and images.",
                     "impact": "Tests the idea before you invest: restates the problem and value, scores how clear the "
                               "brief is, and lists the assumptions and risks to validate first.",
                     "you_see": "Clarity score and gaps, assumptions with how to validate them, risks, questions."},
    "market_researcher": {"stage": "inception", "receives": "The brief, the idea analysis, your benchmark links and "
                                                            "similar projects on this platform.",
                          "impact": "Answers 'does this already exist?': similar products and projects, a review of each "
                                    "of your benchmarks, market gaps, differentiators and an originality verdict.",
                          "you_see": "Similar ideas table, benchmark takeaways, originality (novel to duplicate)."},
    "product_strategist": {"stage": "inception", "receives": "Everything above.",
                           "impact": "Sets the direction: vision, personas, MVP scope, the first requirements to build, "
                                     "success metrics and a proceed / refine / reconsider recommendation.",
                           "you_see": "Recommendation, MVP scope, proposed requirements that are created on approval."},
    "experience_designer": {"stage": "inception", "receives": "Everything above, including the proposed features.",
                            "impact": "Designs the journey before any requirement: how people arrive (entry points), the "
                                      "initial screens, the first-run experience and the main flows through the screens.",
                            "you_see": "Entry points, initial screens (SC-n), flows step by step, navigation, UX questions."},
    "product_owner": {"stage": "analysis", "receives": "Your requirement, the project context, glossary and other requirements.",
                      "impact": "Decides what is built: splits the requirement into features and user stories, writes the "
                                "first acceptance criteria, names the domain concepts and asks you open questions.",
                      "you_see": "Features (F-n), stories (S-n), functional criteria, concepts, open questions."},
    "business_analyst": {"stage": "analysis", "receives": "The requirement plus the Product Owner's stories.",
                         "impact": "Makes the stories safe: adds business rules and edge cases, finds gaps and "
                                   "contradictions, adds missed criteria and links the requirement to related ones.",
                         "you_see": "Business-rule and edge-case criteria, questions for you, links to other requirements."},
    "ux_designer": {"stage": "analysis", "receives": "The stories, rules and edge cases.",
                    "impact": "Defines the experience before any technical design: user flows, screens, behaviour in "
                              "every state, accessibility and exact wording. Frontend tasks inherit its UX criteria.",
                    "you_see": "A UX specification per story and UX acceptance criteria."},
    "solution_architect": {"stage": "analysis", "receives": "Stories, rules and UX specs (and the imported codebase).",
                           "impact": "Designs how it will work: components, API endpoints, data entities, decisions and "
                                     "technical risks. This drives the OpenAPI spec and the backend tasks.",
                           "you_see": "Architecture in the report; endpoints and entities in task briefs and deliverables."},
    "qa_tester": {"stage": "analysis", "receives": "The original requirement and all acceptance criteria.",
                  "impact": "Defines how success is proven, before code exists: functional, edge, negative, UX and "
                            "accessibility test scenarios for every story.",
                  "you_see": "Test scenarios per story; testing tasks that automate them."},
    "scrum_master": {"stage": "analysis", "receives": "Everything above.",
                     "impact": "Turns the analysis into work: backend, frontend, UX, testing and devops tasks with their "
                               "own criteria, estimates and dependencies (no cycles).",
                     "you_see": "Tasks (T-n), estimates, the dependency graph and a suggested sprint goal."},
    "requirements_learner": {"stage": "delivery plan", "receives": "Every analysed requirement with its analysis history "
                                                               "(rounds, feedback, answers, backlog) and what was delivered so far.",
                             "impact": "Understands each requirement before planning: size, readiness, dependencies, "
                                       "risks, and lessons from finished phases and sprints.",
                             "you_see": "Insights per requirement and lessons, on the Plans tab."},
    "delivery_planner": {"stage": "delivery plan", "receives": "The requirements and the Learner's insights.",
                         "impact": "Orders the requirements into delivery phases: dependencies first, then priority, "
                                   "value and risk; each phase with a goal and exit criteria.",
                         "you_see": "Phases (PH-n) of requirement cards; sprints take their tasks from the active phase."},
    "graphic_designer": {"stage": "development (optional)", "receives": "A task that needs graphics, the project and "
                                                                      "story, the kind, formats and notes you chose.",
                         "impact": "Creates logos, icons, illustrations and animations from scratch as SVG; the "
                                   "platform renders PNG and animated GIF. Runs only when you ask.",
                         "you_see": "Variants to choose from; the one you select goes into the task's repository."},
    "task_ux_designer": {"stage": "development (optional)", "receives": "A task, its story and criteria, the "
                                                                      "project's journey, and your notes.",
                         "impact": "Designs how the task works: the flow step by step, every state, interactions, "
                                   "messages and accessibility. Runs only when you ask.",
                         "you_see": "A UX spec and a flow diagram per variant; the one you select goes to the developer."},
    "ui_designer": {"stage": "development (optional)", "receives": "A task, its story and criteria, the chosen UX if "
                                                                 "any, the project's colours, and your notes.",
                    "impact": "Designs how the task's screens look and respond: HTML/CSS mockups, responsive, with "
                              "hover, focus, disabled, loading and error states. Runs only when you ask.",
                    "you_see": "Screen mockups (desktop and mobile previews); the one you select goes to the developer."},
    "api_designer": {"stage": "deliverables", "receives": "The approved analysis report.",
                     "impact": "Writes a complete, validated OpenAPI specification for every designed endpoint.",
                     "you_see": "openapi.yaml/json and swagger.html; the Postman collection is generated from it."},
    "technical_writer": {"stage": "deliverables", "receives": "The analysis report and the OpenAPI spec.",
                         "impact": "Writes the integration guide developers and partner teams follow.",
                         "you_see": "An integration guide in Markdown."},
    "ui_prototyper": {"stage": "deliverables", "receives": "The analysis report with UX specifications.",
                      "impact": "Builds a clickable, offline prototype of every screen with its states and wording.",
                      "you_see": "index.html, styles.css, app.js."},
    "skill_improver": {"stage": "skills", "receives": "A skill and the feedback collected while agents used it.",
                       "impact": "Proposes a better version of the skill for this project; you approve it.",
                       "you_see": "Improvement proposals in the project's Skills tab."},
}

QUALITY_GATES = [
    "Every agent answers in a strict structure that is validated; cross-agent checks (every story has a UX spec, a test "
    "and tasks; task dependencies have no cycles) send problems back to the agent once for repair.",
    "Each agent's output is saved as a checkpoint: a failed or interrupted analysis resumes from the agent that stopped.",
    "Every model call is kept in full (instructions, input, output, model, tokens) as the project's history.",
    "Concepts named by the agents form the project glossary and connect requirements, stories and tasks that share them.",
    "A traceability matrix flags gaps: stories without UX, tests or tasks.",
]

FAQ = [
    {"q": "What does 'simulated' mean?",
     "a": "In simulation mode no language model is called: a simulator answers for each agent from your requirement, "
          "so you can try the whole flow. Switch LLM_DEFAULT_MODE to cloud or local to use real models."},
    {"q": "Can I change what the agents produce?",
     "a": "Yes: request changes with a comment, choose different models, or customize the skills an agent applies in "
          "your project (Skills tab)."},
    {"q": "Do projects affect each other?",
     "a": "No. Requirements, backlogs, history, deliverables and project skills belong to one project. Improved skills "
          "reach other projects only if you promote them to the base project's catalog."},
    {"q": "What happens to rejected or replaced drafts?",
     "a": "They are removed from the backlog, but their reports and the agents' history are kept, and their keys are "
          "never reused."},
]


def build(db: Session) -> dict:
    skill_names = {}
    from app.agents.plan_specs import PLAN_PIPELINE
    from app.agents.design_specs import GRAPHIC_DESIGNER, TASK_UX_DESIGNER, UI_DESIGNER
    for spec in [*INCEPTION_PIPELINE, *PIPELINE, *PLAN_PIPELINE, GRAPHIC_DESIGNER, TASK_UX_DESIGNER, UI_DESIGNER,
                 *DELIVERABLE_AGENTS]:
        skill_names[spec.key] = [f"{s.name} v{s.version}" for s in skill_service.skills_for_agent(db, None, spec.key)]
    agents = []
    for order, spec in enumerate([*INCEPTION_PIPELINE, *PIPELINE, *PLAN_PIPELINE, GRAPHIC_DESIGNER, TASK_UX_DESIGNER,
                                  UI_DESIGNER, *DELIVERABLE_AGENTS, SKILL_IMPROVER], 1):
        choice = default_choice(spec.key)
        agents.append({
            "key": spec.key, "name": spec.display_name, "order": order, **IMPACT[spec.key],
            "instructions": spec.instructions.strip(),
            "output_fields": list(spec.output_type.model_fields),
            "default_model": {"provider": choice.provider, "model": choice.model, "effort": choice.effort},
            "default_skills": skill_names.get(spec.key, []),
        })
    return {
        "title": "How ai-software-team works for your projects",
        "summary": "You describe what a project needs; a team of specialist agents analyses it stage by stage, each "
                   "in its own speciality, and you decide at every gate. Everything they produce is linked, traceable "
                   "to the agent and model that produced it, and exportable as files.",
        "getting_started": GETTING_STARTED,
        "stages": STAGES,
        "agents": agents,
        "deliverables": [{"type": t, "title": TYPES[t].title, "description": TYPES[t].description,
                          "produced_by": TYPES[t].produced_by} for t in ORDER]
                        + [{"type": t, "title": t.capitalize(), "description": reason, "produced_by": None}
                           for t, reason in UNAVAILABLE.items()],
        "quality_gates": QUALITY_GATES,
        "skills": "Agents apply skills: reusable instructions (SKILL.md). A new project starts with the base project's "
                  "skills; you can customize them per project, and feedback from your decisions and from repaired "
                  "outputs makes the Skill Improver propose better versions for your approval.",
        "faq": FAQ,
    }


def _count(label: str, n: int) -> dict:
    return {"label": label, "count": n}


def contributions(agent_key: str, out: dict) -> list[dict]:
    """What one agent added to one requirement (or project idea), counted from its validated output."""
    if agent_key == "idea_analyst":
        return [_count("clarity score (of 5)", out["clarity_score"]), _count("clarity gaps", len(out["clarity_gaps"])),
                _count("assumptions", len(out["assumptions"])), _count("risks", len(out["risks"])),
                _count("questions", len(out["questions"]))]
    if agent_key == "market_researcher":
        return [_count("similar ideas", len(out["similar_ideas"])), _count("benchmarks reviewed", len(out["benchmark_reviews"])),
                _count("market gaps", len(out["market_gaps"])), _count("differentiators", len(out["differentiators"]))]
    if agent_key == "product_strategist":
        return [_count("personas", len(out["personas"])), _count("MVP items", len(out["mvp_in_scope"])),
                _count("proposed requirements", len(out["initial_features"])),
                _count("success metrics", len(out["success_metrics"]))]
    if agent_key == "experience_designer":
        return [_count("entry points", len(out["entry_points"])), _count("initial screens", len(out["screens"])),
                _count("flows", len(out["flows"])), _count("first-run steps", len(out["first_run_experience"]))]
    if agent_key == "product_owner":
        stories = [s for f in out["features"] for s in f["stories"]]
        return [_count("features", len(out["features"])), _count("user stories", len(stories)),
                _count("functional criteria", sum(len(s["acceptance_criteria"]) for s in stories)),
                _count("domain concepts", len(out["concepts"])), _count("open questions", len(out["open_questions"]))]
    if agent_key == "business_analyst":
        return [_count("business rules", len(out["business_rules"])), _count("edge cases", len(out["edge_cases"])),
                _count("added criteria", len(out["additional_acceptance_criteria"])), _count("gaps found", len(out["gaps"])),
                _count("links to other requirements", len(out["related_requirements"]))]
    if agent_key == "ux_designer":
        specs = out["story_specs"]
        return [_count("UX specifications", len(specs)), _count("screens", sum(len(s["screens"]) for s in specs)),
                _count("UI states", sum(len(s["states"]) for s in specs)),
                _count("UX criteria", sum(len(s["ux_acceptance_criteria"]) for s in specs)),
                _count("accessibility requirements", sum(len(s["accessibility"]) for s in specs))]
    if agent_key == "solution_architect":
        return [_count("components", len(out["components"])), _count("API endpoints", len(out["api_endpoints"])),
                _count("data entities", len(out["data_entities"])), _count("decisions", len(out["decisions"])),
                _count("technical risks", len(out["technical_risks"]))]
    if agent_key == "qa_tester":
        scenarios = out["test_scenarios"]
        by_type: dict[str, int] = {}
        for s in scenarios:
            by_type[s["type"]] = by_type.get(s["type"], 0) + 1
        return [_count("test scenarios", len(scenarios))] + [_count(f"{t} tests", n) for t, n in sorted(by_type.items())]
    if agent_key == "scrum_master":
        tasks = out["tasks"]
        by_type: dict[str, int] = {}
        for t in tasks:
            by_type[t["type"]] = by_type.get(t["type"], 0) + 1
        return ([_count("tasks", len(tasks)), _count("story points", sum(t["estimate_points"] for t in tasks)),
                 _count("dependencies", sum(len(t["depends_on"]) for t in tasks))]
                + [_count(f"{t} tasks", n) for t, n in sorted(by_type.items())])
    return []


# --- Arabic ---------------------------------------------------------------------------------------------------

GETTING_STARTED_AR = [
    ("أنشئ المشروع مع وصفه",
     "المشروع هو المنتج الداخلي الذي تبنيه. صِف الفكرة والمشكلة والمستخدمين والأهداف والأمثلة والقيود ومؤشرات النجاح، "
     "وأضف روابط للمقارنة وصوراً (نماذج، رسومات، لقطات شاشة). كلما كان الوصف أغنى كان عمل الوكلاء أدق. "
     "ويمكنك أيضاً استيراد مشروع قائم من Git أو ملف ZIP."),
    ("حلّل الفكرة",
     "قبل أي متطلب، يقيّم ثلاثة وكلاء الفكرة، ويبحثون عن أفكار مشابهة (منتجات معروفة، وروابطك، ومشاريع أخرى على المنصة)، "
     "ويوصون بالمضي أو التحسين أو إعادة النظر. عند اعتمادك تصبح الميزات المقترحة أول متطلبات المشروع."),
    ("أضف متطلباً (مهمة)",
     "اكتب ما تحتاجه بلغة بسيطة: لمن هو، وماذا يجب أن يستطيع فعله، وأي قاعدة تعرفها. يحصل كل متطلب على رقم ثابت (R-1، R-2، ...)."),
    ("اختر النماذج (اختياري)",
     "اختر نموذجاً واحداً لكل الوكلاء أو نموذجاً لكل وكيل، مع مستوى الجهد. في وضع المحاكاة لا يُستدعى أي نموذج، فتجرّب كل شيء دون تكلفة."),
    ("حلّل المتطلب",
     "ستة وكلاء متخصصون يحللون المتطلب واحداً بعد الآخر. تابع عمل كل منهم، وشاهد النموذج والمهارات التي استخدمها، وافتح مدخلاته ومخرجاته."),
    ("راجع وقرّر",
     "اقرأ تقرير التحليل ومسودة الـ Backlog، ثم اعتمدها، أو اطلب تعديلات بتعليق (فيعيد الوكلاء التحليل بتعليقك)، أو ارفضها."),
    ("استخرج المخرجات",
     "ولّد الملفات التي تحتاجها المهمة: OpenAPI وSwagger، ومجموعة Postman، ودليل تكامل، ونموذج HTML أولي، وتدفقات الشاشات، "
     "ومخططات، وملف Excel. يقترح النظام ما يناسب منها."),
    ("سلّم المهام للتطوير",
     "لكل مهمة موجز يحمل أثرها كاملاً: سبب وجودها، ومعاييرها، ومواصفة تجربة المستخدم، والـ API، والاختبارات، والاعتماديات، ومن حلل كل جزء."),
]

STAGES_AR = {
    "inception": ("تحليل الفكرة", "تُقيَّم فكرة المشروع، وتُقارن بالأفكار المشابهة، وتتحول إلى توجه للمنتج وأول المتطلبات. "
                                  "لا يبدأ تحليل المتطلبات إلا بعد اعتمادك للفكرة أو تخطي هذه المرحلة."),
    "intake": ("استقبال المتطلب", "يُحفظ المتطلب برقم ثابت ويُربط بالمشروع وبالكود المستورد إن وُجد. تعديله بعد اعتماد تحليله "
               "يُسجِّل التغيير وأثره على تجربة المستخدم عبر خريطة المعرفة (قصصه، والقصص المرتبطة بمفاهيم أو علاقات مشتركة، "
               "والشاشات التي يجب إعادة النظر فيها)، ثم يراجع مصمم UX المواصفات المتأثرة، ولا تتغير إلا باعتمادك."),
    "analysis": ("التحليل بفريق الوكلاء", "وكلاء المنتج والأعمال وتجربة المستخدم والتصميم التقني والجودة والتخطيط يحولون المتطلب "
                                         "إلى Backlog مترابط ومُتحقق منه. كل وكيل يرى عمل من قبله."),
    "approval": ("الاعتماد البشري", "لا شيء يتقدم دون قرارك. تعليقاتك أيضاً ملاحظات تحسّن مهارات الوكلاء."),
    "deliverables": ("المخرجات", "مواصفات ومجموعات ونماذج أولية وأدلة ومخططات وملفات Excel تُولَّد من التحليل المعتمد."),
    "sprint": ("تخطيط الـ Sprint ولوحة المهام", "يقترح مدير الـ Scrum الـ Sprint من المهام المعتمدة حسب الأولوية والاعتماديات "
               "والسعة، ويشرح سبب استبعاد كل مهمة. بعد اعتمادك تصبح المهام جاهزة وتتنقل على اللوحة عبر آلة حالات: جاهزة، قيد "
               "التنفيذ، مراجعة الكود، جاهزة للاختبار، قيد الاختبار، منجزة. لا تبدأ مهمة قبل إنجاز اعتمادياتها (تعريف الجاهزية)، "
               "ولا تُنجز دون اجتياز المراجعة ونجاح الاختبارات (تعريف الإنجاز). كل انتقال يُسجَّل في سجل المهمة."),
    "development": ("التطوير", "وكيلا تطوير الواجهة الخلفية والأمامية ينفذان كل مهمة من الـ Sprint النشط في نسخة عمل وفرع "
                    "خاصين بها (task/T-n) وفق موجزها ومع اختباراتها. تعمل الاختبارات في بيئة معزولة، ويعود الفشل إلى الوكيل ثم "
                    "إلى الإنسان. التغيير الناجح يُحفظ في commit وتنتقل المهمة إلى مراجعة الكود. لا يكتب الوكيل خارج مهمته ولا "
                    "على main ولا يرفع شيئاً. عند إنجاز المهمة يُدمج فرعها في فرع الـ Sprint لتبني عليه المهام المعتمدة عليها، "
                    "ومهام الواجهة تحصل على Mock Server من عقد الـ API المعتمد."),
    "review_test": ("المراجعة والاختبار", "بعد نجاح اختبارات المطور، يفحص مراجع الكود ومراجع الأمان التغيير، ويفحص مراجع تجربة المستخدم "
                    "الشاشات المنفذة لمهام الواجهة مقابل مواصفة UX مع فحص WCAG آلي (ولقطات شاشة للحاسوب والجوال في حاوية Docker). وأي ملاحظة حرجة أو عالية "
                    "تعيده إلى المطور. ثم يكتب المختبر اختبارات مستقلة في qa/ من معايير القبول وسيناريوهات الاختبار الأصلية، دون "
                    "أن يرى ملخص المطور أو اختباراته، ولا يستطيع المطور تعديلها. الفشل يفتح خطأ (B-n) بخطواته والمتوقع والفعلي "
                    "ويعيد المهمة إلى المطور، ثم تُعاد الاختبارات نفسها بعد الإصلاح. بعد ثلاث جولات فاشلة تنتقل المهمة إلى إنسان، "
                    "ونجاح الاختبارات ينجز المهمة."),
    "release": ("الإصدار", "عندما يكون في الـ Sprint مهام منجزة، يضيف مهندس DevOps ملف Dockerfile وسير عمل CI أو يراجعهما، "
                "وتعمل اختبارات كل المهام على فرع الـ Sprint، ويُفحص التغيير بحثاً عن أسرار. تعتمد أنت الإصدار، فيُرفع فرع "
                "الـ Sprint إلى فرع ai-team/ (وليس الفرع الأساسي أبداً) ويُفتح Pull Request بملاحظات الإصدار (و Issue لكل قصة "
                "اختيارياً). عند نجاح فحوص CI تعتمد الدمج، وتُقرأ الفحوص مرة أخرى قبل الدمج مباشرة. في المحاكاة يقوم المستودع "
                "المحلي مقام GitHub ولا يخرج شيء من الجهاز."),
}

IMPACT_AR = {
    "idea_analyst": ("وصف المشروع وروابطه وصوره.",
                     "يختبر الفكرة قبل أن تستثمر فيها: يعيد صياغة المشكلة والقيمة، ويقيّم وضوح الوصف، ويحدد الافتراضات والمخاطر التي يجب التحقق منها أولاً.",
                     "درجة الوضوح والفجوات، والافتراضات وطرق التحقق منها، والمخاطر، والأسئلة."),
    "market_researcher": ("الوصف، وتحليل الفكرة، وروابط المقارنة، والمشاريع المشابهة على المنصة.",
                          "يجيب عن سؤال: هل الفكرة موجودة؟ أفكار ومنتجات مشابهة، ومراجعة لكل رابط أضفته، وفجوات السوق، وعناصر التميز، وحكم على الأصالة.",
                          "جدول الأفكار المشابهة، وخلاصة كل رابط، والأصالة (جديدة حتى مكررة)."),
    "product_strategist": ("كل ما سبق.",
                           "يحدد الاتجاه: الرؤية، والشخصيات، ونطاق النسخة الأولى، وأول المتطلبات، ومؤشرات النجاح، وتوصية بالمضي أو التحسين أو إعادة النظر.",
                           "التوصية، ونطاق النسخة الأولى، والمتطلبات المقترحة التي تُنشأ عند الاعتماد."),
    "experience_designer": ("كل ما سبق، ومنها الميزات المقترحة.",
                            "يصمم رحلة المستخدم قبل أي متطلب: كيف يصل الناس (نقاط الدخول)، والشاشات الأولى، وتجربة الاستخدام الأول، والمسارات الرئيسية بين الشاشات.",
                            "نقاط الدخول، والشاشات الأولى (SC-n)، والمسارات خطوة بخطوة، والتنقل، وأسئلة تجربة المستخدم."),
    "product_owner": ("متطلبك، وسياق المشروع، وقاموس المفاهيم، والمتطلبات الأخرى.",
                      "يحدد ما سيُبنى: يقسم المتطلب إلى ميزات وقصص مستخدم، ويكتب أول معايير القبول، ويسمي مفاهيم المجال، ويسألك الأسئلة المفتوحة.",
                      "الميزات (F-n)، والقصص (S-n)، والمعايير الوظيفية، والمفاهيم، والأسئلة."),
    "business_analyst": ("المتطلب وقصص مالك المنتج.",
                         "يجعل القصص آمنة: يضيف قواعد العمل والحالات الحدية، ويكتشف الفجوات والتعارضات، ويربط المتطلب بالمتطلبات ذات الصلة.",
                         "معايير قواعد العمل والحالات الحدية، وأسئلة لك، وروابط بمتطلبات أخرى."),
    "ux_designer": ("القصص والقواعد والحالات الحدية.",
                    "يحدد التجربة قبل أي تصميم تقني: مسارات المستخدم، والشاشات، والسلوك في كل حالة، وإمكانية الوصول، والنصوص الظاهرة. مهام الواجهة ترث معاييره.",
                    "مواصفة تجربة مستخدم لكل قصة، ومعايير قبول لتجربة المستخدم."),
    "solution_architect": ("القصص والقواعد ومواصفات تجربة المستخدم (والكود المستورد).",
                           "يصمم طريقة العمل: المكونات، ونقاط الـ API، وكيانات البيانات، والقرارات، والمخاطر التقنية. يقود هذا مواصفة OpenAPI ومهام الواجهة الخلفية.",
                           "التصميم التقني في التقرير، والـ API والكيانات في موجز المهام والمخرجات."),
    "qa_tester": ("المتطلب الأصلي وكل معايير القبول.",
                  "يحدد كيف يُثبت النجاح قبل كتابة الكود: سيناريوهات وظيفية وحدية وسلبية ولتجربة المستخدم وإمكانية الوصول لكل قصة.",
                  "سيناريوهات اختبار لكل قصة، ومهام اختبار تؤتمتها."),
    "requirements_learner": ("كل متطلب محلَّل مع سجل تحليله (الجولات، ملاحظات المالك، الإجابات، المهام) وما سُلّم حتى الآن.",
                             "يفهم كل متطلب قبل التخطيط: الحجم والجاهزية والاعتماديات والمخاطر، ودروس المراحل والسبرنتات المنجزة.",
                             "رؤى لكل متطلب ودروس، في تبويب الخطط."),
    "delivery_planner": ("المتطلبات ورؤى متعلّم المتطلبات.",
                         "يرتب المتطلبات في مراحل تسليم: الاعتماديات أولاً ثم الأولوية والقيمة والمخاطر، ولكل مرحلة هدف ومعايير إنجاز.",
                         "مراحل (PH-n) من بطاقات المتطلبات؛ يأخذ السبرنت مهامه من المرحلة النشطة."),
    "graphic_designer": ("مهمة تحتاج رسومات، والمشروع والقصة، والنوع والصيغ والملاحظات التي تختارها.",
                         "يصمم الشعارات والأيقونات والرسوم التوضيحية والرسوم المتحركة من الصفر بصيغة SVG، وتُولَّد منها PNG وGIF متحركة. يعمل فقط عندما تطلب.",
                         "تصاميم بديلة تختار منها؛ ما تختاره يُوضع في مستودع المهمة."),
    "task_ux_designer": ("مهمة وقصتها ومعاييرها، ورحلة المشروع، وملاحظاتك.",
                         "يصمم كيف تعمل المهمة: التدفق خطوة بخطوة، وكل حالة، والتفاعلات، والرسائل، وإمكانية الوصول. يعمل فقط عندما تطلب.",
                         "مواصفة تجربة ومخطط تدفق لكل بديل؛ ما تختاره يصل إلى المطور."),
    "ui_designer": ("مهمة وقصتها ومعاييرها، وتجربة المستخدم المختارة إن وجدت، وألوان المشروع، وملاحظاتك.",
                    "يصمم شكل شاشات المهمة واستجابتها: نماذج HTML/CSS متجاوبة مع حالات التمرير والتركيز والتعطيل والتحميل والخطأ. يعمل فقط عندما تطلب.",
                    "نماذج شاشات (معاينة سطح المكتب والجوال)؛ ما تختاره يصل إلى المطور."),
    "scrum_master": ("كل ما سبق.",
                     "يحول التحليل إلى عمل: مهام للواجهة الخلفية والأمامية وتجربة المستخدم والاختبار والتشغيل، لكل منها معاييرها وتقديرها واعتمادياتها.",
                     "المهام (T-n)، والتقديرات، ومخطط الاعتماديات، وهدف Sprint مقترح."),
    "api_designer": ("تقرير التحليل المعتمد.", "يكتب مواصفة OpenAPI كاملة ومتحققاً منها لكل نقطة API مصممة.",
                     "openapi.yaml و json وصفحة swagger.html، وتُولَّد منها مجموعة Postman."),
    "technical_writer": ("تقرير التحليل ومواصفة OpenAPI.", "يكتب دليل التكامل الذي يتبعه المطورون والفرق الشريكة.", "دليل تكامل بصيغة Markdown."),
    "ui_prototyper": ("تقرير التحليل مع مواصفات تجربة المستخدم.", "يبني نموذجاً أولياً تفاعلياً يعمل دون اتصال لكل شاشة بحالاتها ونصوصها.",
                      "index.html و styles.css و app.js."),
    "skill_improver": ("مهارة والملاحظات التي جُمعت أثناء استخدامها.", "يقترح نسخة أفضل من المهارة لهذا المشروع، وتعتمدها أنت.",
                       "مقترحات التحسين في تبويب المهارات."),
}

QUALITY_GATES_AR = [
    "كل وكيل يجيب ببنية صارمة يُتحقق منها، وفحوص بين الوكلاء (لكل قصة مواصفة تجربة مستخدم واختبار ومهام، ولا حلقات في الاعتماديات) تعيد المشاكل للوكيل مرة واحدة للإصلاح.",
    "يُحفظ مخرج كل وكيل كنقطة استئناف: التحليل الفاشل أو المقطوع يستأنف من الوكيل الذي توقف.",
    "كل استدعاء لنموذج يُحفظ بالكامل (التعليمات، والمدخل، والمخرج، والنموذج، والتوكنات) كسجل للمشروع.",
    "المفاهيم التي يسميها الوكلاء تكوّن قاموس المشروع وتربط المتطلبات والقصص والمهام التي تشترك فيها.",
    "مصفوفة التتبع تُظهر الفجوات: قصص بلا تجربة مستخدم أو اختبارات أو مهام.",
]

FAQ_AR = [
    ("ماذا تعني كلمة 'محاكاة'؟", "في وضع المحاكاة لا يُستدعى أي نموذج لغوي: يجيب محاكٍ عن كل وكيل من نص متطلبك لتجربة المسار كاملاً. "
                                  "غيّر LLM_DEFAULT_MODE إلى cloud أو local لاستخدام نماذج حقيقية."),
    ("هل أستطيع تغيير ما ينتجه الوكلاء؟", "نعم: اطلب تعديلات بتعليق، أو اختر نماذج أخرى، أو خصص المهارات التي يطبقها الوكيل في مشروعك (تبويب المهارات)."),
    ("هل تؤثر المشاريع على بعضها؟", "لا. المتطلبات والـ Backlog والسجل والمخرجات ومهارات المشروع تخص مشروعاً واحداً. "
                                    "المهارات المحسنة تصل للمشاريع الأخرى فقط إذا رقيتها إلى كتالوج المشروع الأساسي."),
    ("ماذا يحدث للمسودات المرفوضة أو المستبدلة؟", "تُحذف من الـ Backlog، لكن تقاريرها وسجل الوكلاء يبقيان، ولا يُعاد استخدام أرقامها."),
]

DELIVERABLES_AR = {
    "openapi": ("مواصفة OpenAPI مع صفحة Swagger", "ملفا openapi.yaml و openapi.json متحقق منهما، وصفحة swagger.html لتصفحهما"),
    "postman_collection": ("مجموعة Postman", "مجموعة Postman تُولَّد من مواصفة OpenAPI مع المتغيرات واختبارات الاستجابة"),
    "integration_guide": ("دليل التكامل", "دليل Markdown: المصادقة، ونقاط الـ API بأمثلة، والمسارات، والأخطاء، وقواعد العمل، وقائمة الاختبار"),
    "html_prototype": ("نموذج HTML/CSS/JS أولي", "نموذج تفاعلي يعمل دون اتصال لكل شاشة مع مبدّل للحالات"),
    "screen_flows": ("تدفقات الشاشات", "مخطط مسار لكل قصة مع الشاشات والحالات والنصوص (Markdown و Mermaid)"),
    "diagrams": ("المخططات", "مخططات Mermaid: خريطة الـ Backlog، والاعتماديات، والمكونات، ونموذج البيانات، وخريطة المفاهيم"),
    "excel_workbook": ("ملف Excel", "القصص، والمعايير، ومواصفات تجربة المستخدم، والاختبارات، والمهام، ونقاط الـ API، والتتبع، والمفاهيم"),
    "figma": ("Figma", "واجهة Figma البرمجية لا تسمح بإنشاء تصاميم. ولّد نموذج HTML واستورده إلى Figma بإضافة تحويل HTML."),
    "images": ("الصور", "توليد لقطات الشاشة يحتاج متصفحاً داخل الحاوية، وهو غير مثبت بعد."),
}


def build_localized(db: Session, lang: str) -> dict:
    from app import guide_flow
    guide = build(db)
    if lang != "ar":
        return guide_flow.extend(guide, "en")
    from app.i18n import AGENT_NAMES_AR

    guide["title"] = "كيف يعمل ai-software-team لمشاريعك"
    guide["summary"] = ("تصف ما يحتاجه المشروع، فيحلله فريق من الوكلاء المتخصصين مرحلة بمرحلة، كلٌّ في تخصصه، وأنت تقرر "
                        "عند كل بوابة. كل ما ينتجونه مترابط، ويُعرف الوكيل والنموذج الذي أنتجه، ويمكن استخراجه كملفات.")
    guide["getting_started"] = [{**step, "title": GETTING_STARTED_AR[i][0], "text": GETTING_STARTED_AR[i][1]}
                                for i, step in enumerate(guide["getting_started"])]
    guide["stages"] = [{**s, "title": STAGES_AR[s["key"]][0], "text": STAGES_AR[s["key"]][1]} for s in guide["stages"]]
    for agent in guide["agents"]:
        receives, impact, you_see = IMPACT_AR[agent["key"]]
        agent.update(name=AGENT_NAMES_AR.get(agent["name"], agent["name"]), receives=receives, impact=impact, you_see=you_see)
    guide["deliverables"] = [{**d, "title": DELIVERABLES_AR[d["type"]][0], "description": DELIVERABLES_AR[d["type"]][1]}
                             for d in guide["deliverables"]]
    guide["quality_gates"] = QUALITY_GATES_AR
    guide["skills"] = ("يطبق الوكلاء مهارات: تعليمات قابلة لإعادة الاستخدام (SKILL.md). يبدأ كل مشروع جديد بمهارات المشروع "
                       "الأساسي، ويمكنك تخصيصها لكل مشروع، والملاحظات من قراراتك ومن المخرجات التي احتاجت إصلاحاً تجعل "
                       "محسّن المهارات يقترح نسخاً أفضل تعتمدها أنت.")
    guide["faq"] = [{"q": q, "a": a} for q, a in FAQ_AR]
    return guide_flow.extend(guide, "ar")
