"""The guide's life cycle, task flow, project folder layouts and what is new: the visual part of "How it works", in
English and Arabic, merged into the guide (app/guide.py)."""

# who acts in each phase: you decide, agents work, the platform does it by itself
LIFECYCLE = [
    {"key": "idea", "icon": "💡", "actor": "agents", "tab": "idea",
     "title": ("Idea analysis", "تحليل الفكرة"),
     "text": ("Four agents assess the brief, look for similar products, propose the MVP, the first requirements, the "
              "user journey and the technology. You approve, request changes or skip.",
              "أربعة وكلاء يقيّمون الفكرة ويبحثون عن منتجات مشابهة ويقترحون الـ MVP وأول المتطلبات ورحلة المستخدم والتقنية. "
              "أنت تعتمد أو تطلب تعديلات أو تتخطى.")},
    {"key": "technology", "icon": "🧱", "actor": "you", "tab": "idea",
     "title": ("Technology & first version", "التقنية والنسخة الأولى"),
     "text": ("You confirm the suggested technology (a Flutter mobile app, a website, a Python service...). The "
              "platform makes the first output, a hello world with the project's name and idea, tests it and makes it "
              "version v1 (with its APK for a mobile app). Analysis and code wait for this step.",
              "تؤكد التقنية المقترحة (تطبيق Flutter، موقع، خدمة Python...). تنشئ المنصة أول مخرج: صفحة «مرحباً» باسم "
              "المشروع وفكرته، تختبرها وتجعلها النسخة v1 (مع ملف APK لتطبيق الجوال). التحليل والكود ينتظران هذه الخطوة.")},
    {"key": "analysis", "icon": "🔬", "actor": "agents", "tab": "requirements",
     "title": ("Requirement analysis", "تحليل المتطلبات"),
     "text": ("Six agents turn each requirement into epics, stories (criteria, UX, tests) and tasks, following the "
              "technology, the sub-projects and the project knowledge. The architect may propose a new sub-project. "
              "You approve each analysis.",
              "ستة وكلاء يحولون كل متطلب إلى ملاحم وقصص (معايير، تجربة مستخدم، اختبارات) ومهام، وفق التقنية والمشاريع "
              "الفرعية ومعرفة المشروع. قد يقترح المعماري مشروعاً فرعياً جديداً. أنت تعتمد كل تحليل.")},
    {"key": "plan", "icon": "🗺️", "actor": "agents", "tab": "plans",
     "title": ("Delivery plan & sprints", "خطة التسليم والسبرنتات"),
     "text": ("The Delivery Planner groups approved epics into phases; the Scrum Master proposes a sprint within your "
              "capacity and the dependencies. You approve the sprint.",
              "مخطط التسليم يجمع الملاحم المعتمدة في مراحل، ومدير السبرنت يقترح سبرنتاً ضمن سعتك واعتماديات المهام. "
              "أنت تعتمد السبرنت.")},
    {"key": "build", "icon": "⚙️", "actor": "agents", "tab": "sprints",
     "title": ("Development, review, testing", "التطوير والمراجعة والاختبار"),
     "text": ("Run the sprint: each task's developer agent reads the project, writes code and tests in its own "
              "branch (taking the sprint's latest work first); the tests run in the sandbox; reviewers and the Tester "
              "check it. Done tasks merge into the sprint branch and add their notes to the project knowledge.",
              "شغّل السبرنت: الوكيل المطور لكل مهمة يقرأ المشروع ويكتب الكود والاختبارات في فرعه (بعد أخذ آخر عمل "
              "السبرنت)، وتعمل الاختبارات في بيئة معزولة، ثم يراجعها المراجعون والمختبِر. المهام المنجزة تُدمج في فرع "
              "السبرنت وتضيف ملاحظاتها إلى معرفة المشروع.")},
    {"key": "decide", "icon": "⚠️", "actor": "you", "tab": "sprints",
     "title": ("Your decisions", "قراراتك"),
     "text": ("A card an agent cannot finish (tests still failing, three failed rounds) waits in human review: accept "
              "it as done, send it back with your instructions, move it or cancel it. A done card can be reopened. "
              "You can also do any task yourself with Claude Code (🧑‍💻).",
              "البطاقة التي لا يستطيع الوكيل إنهاءها (اختبارات فاشلة، ثلاث جولات فاشلة) تنتظر المراجعة البشرية: اقبلها "
              "كمنجزة، أو أعدها بتعليماتك، أو انقلها، أو ألغها. يمكن إعادة فتح البطاقة المنجزة، ويمكنك تنفيذ أي مهمة "
              "بنفسك عبر Claude Code (🧑‍💻).")},
    {"key": "version", "icon": "📦", "actor": "platform", "tab": "releases",
     "title": ("Versions & the app", "النسخ والتطبيق"),
     "text": ("A finished sprint merges into develop. A version takes the previous one plus the chosen done tasks and "
              "your own commits, tags it, writes HOW-TO-RUN.md, and builds what you ship (the APK of a mobile app). "
              "Download it as files, a Git bundle or the app.",
              "السبرنت المنتهي يُدمج في develop. النسخة تأخذ السابقة مع المهام المنجزة المختارة وتعديلاتك، وتضع وسماً، "
              "وتكتب HOW-TO-RUN.md، وتبني ما تسلّمه (APK لتطبيق الجوال). نزّلها كملفات أو حزمة Git أو التطبيق.")},
]

# the journey of a sprint card: (state, title, who moves it on)
TASK_FLOW = [
    ("ready", ("Ready", "جاهزة"), ("planned in an approved sprint", "ضمن سبرنت معتمد")),
    ("in_progress", ("In progress", "قيد التنفيذ"), ("the developer agent writes code and tests", "الوكيل المطور يكتب الكود والاختبارات")),
    ("code_review", ("Code review", "مراجعة الكود"), ("code, security (and UX) reviewers", "مراجعو الكود والأمان (وتجربة المستخدم)")),
    ("testing", ("Testing", "الاختبار"), ("the Tester's independent tests", "اختبارات المختبِر المستقلة")),
    ("done", ("Done", "منجزة"), ("merged into the sprint branch", "دُمجت في فرع السبرنت")),
]
TASK_LOOPS = [
    (("Changes requested → back to the developer", "طُلبت تعديلات ← تعود إلى المطور")),
    (("Bug found → back to the developer (same tests re-run)", "وُجد خطأ ← تعود إلى المطور (تُعاد الاختبارات نفسها)")),
    (("3 failed rounds or tests still failing → human review: you decide", "3 جولات فاشلة أو اختبارات فاشلة ← مراجعة بشرية: أنت تقرر")),
    (("A new sprint starts the card afresh: retries, labels and notes of an earlier sprint do not carry over",
      "سبرنت جديد يبدأ البطاقة من جديد: لا تنتقل المحاولات والتسميات والملاحظات من سبرنت سابق")),
]

LAYOUT_SIMPLE = """<project>/
├── CLAUDE.md · AGENTS.md · .cursor/rules/
├── docs/     requirements · architecture · database-schema · coding-standards · HOW-TO-RUN
├── .agent/   project-context · decisions · pitfalls · current-sprint · task-handoffs/
├── analysis/ · releases/
└── source/   the Git repository"""
LAYOUT_EXPANDED = """<project>/
├── CLAUDE.md · AGENTS.md          the whole project + map of sub-projects
├── docs/     requirements · architecture · contracts
├── .agent/   decisions · pitfalls · current-sprint (the whole sprint)
├── <sub-project-1>/
│   ├── source/                     its own Git repository
│   ├── docs/ · .agent/             its knowledge, tasks, hand-offs
│   └── CLAUDE.md · AGENTS.md
└── <sub-project-2>/ …"""

KNOWLEDGE_LOOP = [
    ("Agents receive the project knowledge with every task (and code agents read the project folder).",
     "يتلقى الوكلاء معرفة المشروع مع كل مهمة (ويقرأ وكلاء الكود مجلد المشروع)."),
    ("A done task adds its developer's notes; a mistake rejected twice becomes a pitfall.",
     "المهمة المنجزة تضيف ملاحظات مطورها، والخطأ المرفوض مرتين يصبح مشكلة معروفة."),
    ("You edit any line; it is written to AGENTS.md, CLAUDE.md, docs/ and .agent/ for every tool.",
     "تعدّل أي سطر، ويُكتب في AGENTS.md وCLAUDE.md وdocs/ و.agent/ لكل أداة."),
]

WHATS_NEW = [
    ("Technology & first version", "Choose the technology at the start; the first version is a hello world built the right way (Idea tab).",
     "التقنية والنسخة الأولى", "اختر التقنية في البداية؛ النسخة الأولى صفحة «مرحباً» مبنية بالطريقة الصحيحة (تبويب الفكرة)."),
    ("Built for your stack", "Every phase follows the project's technology, chosen by you or suggested by the agents: "
     "its tests run in a sandbox for that stack, and each version is delivered as what the stack produces: an app to "
     "install, a website, an API service, a script.",
     "مبني على تقنية مشروعك", "كل مرحلة تتبع تقنية المشروع التي تختارها أو يقترحها الوكلاء: اختباراتها تعمل في بيئة "
     "معزولة لتلك التقنية، وتُسلَّم كل نسخة بما تنتجه التقنية: تطبيق للتثبيت، أو موقع، أو خدمة API، أو سكربت."),
    ("Project knowledge", "Architecture, database, standards, decisions, pitfalls and contracts that every agent follows (Code & run).",
     "معرفة المشروع", "البنية وقاعدة البيانات والمعايير والقرارات والمشكلات المعروفة والعقود التي يلتزم بها كل وكيل (الكود والتشغيل)."),
    ("Agents read the project", "Code agents on Claude Code look up the code and knowledge themselves, read-only.",
     "الوكلاء يقرؤون المشروع", "وكلاء الكود على Claude Code يبحثون في الكود والمعرفة بأنفسهم، للقراءة فقط."),
    ("Sub-projects", "One project can hold several apps or services; the folder expands only when a second one is added.",
     "المشاريع الفرعية", "يمكن أن يضم المشروع عدة تطبيقات أو خدمات، ويتوسع المجلد فقط عند إضافة الثاني."),
    ("Your decision on a card", "Accept as done, send back, reopen: from the card in human review or done.",
     "قرارك على البطاقة", "اقبلها كمنجزة أو أعدها أو أعد فتحها، من البطاقة في المراجعة البشرية أو المنجزة."),
    ("Claude Code yourself", "🧑‍💻 on a card: do the task in the real project; Claude Code's report file moves the card "
     "(to review, or done if you trust it) and the sprint goes on.",
     "Claude Code بنفسك", "🧑‍💻 على البطاقة: نفّذ المهمة في المشروع الحقيقي؛ ملف تقرير Claude Code ينقل البطاقة (إلى "
     "المراجعة، أو منجزة إن وثقت به) ويستمر السبرنت."),
    ("Cleaner Git", "Build output is never committed; simple conflicts settle themselves; a task takes the sprint's latest work.",
     "Git أنظف", "مخرجات البناء لا تُحفظ أبداً، والتعارضات البسيطة تُحل تلقائياً، والمهمة تأخذ آخر عمل السبرنت."),
    ("Dates and links", "Created and updated dates with sorting in the Backlog; each requirement shows the items its analysis produced.",
     "التواريخ والروابط", "تواريخ الإنشاء والتحديث مع الترتيب في الـ Backlog، وكل متطلب يعرض ما أنتجه تحليله."),
]

ACTORS = {"you": ("You decide", "أنت تقرر"), "agents": ("Agents work", "الوكلاء يعملون"),
          "platform": ("The platform does it", "المنصة تنفّذ")}

EXTRA_STEPS = {  # getting started: inserted after the step with this index
    1: [("Confirm the technology", "In the Idea tab, confirm the suggested technology: the platform makes the first "
         "version (a hello world built the right way). Requirement analysis and code wait for it.",
         "UI: Idea → Technology & first version. API: PUT /projects/{id}/technology",
         "أكّد التقنية", "في تبويب الفكرة أكّد التقنية المقترحة: تنشئ المنصة النسخة الأولى (صفحة «مرحباً» مبنية "
         "بالطريقة الصحيحة). تحليل المتطلبات والكود ينتظرانها.")],
    7: [("Run the sprint and decide", "Run the sprint: agents develop, review and test each task in dependency order. "
         "Cards that need you wait in human review with a decision box; finish the sprint and make a version (with "
         "its app).", "UI: Sprints → Run the sprint · Releases → Make a version",
         "شغّل السبرنت وقرّر", "شغّل السبرنت: يطوّر الوكلاء كل مهمة ويراجعونها ويختبرونها بترتيب الاعتماديات. البطاقات "
         "التي تحتاجك تنتظر في المراجعة البشرية مع مربع القرار؛ أنهِ السبرنت وأنشئ نسخة (مع تطبيقها)."),
        ("Keep the knowledge right", "Review the project knowledge now and then: correct or remove lines, add the "
         "decisions agents must follow.", "UI: Code & run → Project knowledge",
         "حافظ على صحة المعرفة", "راجع معرفة المشروع من حين لآخر: صحّح أو احذف الأسطر وأضف القرارات التي يجب أن "
         "يتبعها الوكلاء.")],
}

STAGE_UPDATES = {
    "development": ("Developer agents implement each task of the active sprint in its own Git branch (task/T-n), after "
                    "taking the sprint's latest work, following its brief, the technology and the project knowledge; "
                    "on Claude Code they also read the project folder (read-only). Tests run in the sandbox (Python, "
                    "Node.js, Flutter..., for the project's technology); failures go back to the agent, then to a person. Build output is "
                    "never committed. A passing change goes to code review; a done task is merged into the sprint "
                    "branch and its notes join the project knowledge.",
                    "ينفّذ الوكلاء المطورون كل مهمة من السبرنت النشط في فرع Git خاص بها (task/T-n) بعد أخذ آخر عمل "
                    "السبرنت، وفق موجزها والتقنية ومعرفة المشروع؛ وعلى Claude Code يقرؤون مجلد المشروع أيضاً (للقراءة "
                    "فقط). تعمل الاختبارات في بيئة معزولة (لتقنية المشروع: Python أو Node.js أو Flutter...)، والفشل يعود للوكيل ثم "
                    "لشخص. مخرجات البناء لا تُحفظ أبداً. التغيير الناجح يذهب للمراجعة، والمهمة المنجزة تُدمج في فرع "
                    "السبرنت وتنضم ملاحظاتها إلى معرفة المشروع."),
}

NEW_STAGES = [  # inserted after the stage with this key
    ("inception", {"key": "technology", "status": "available",
                   "title": ("Technology & first version", "التقنية والنسخة الأولى"),
                   "text": (LIFECYCLE[1]["text"][0], LIFECYCLE[1]["text"][1])}),
    ("review_test", {"key": "versions", "status": "available",
                     "title": ("Versions and the app", "النسخ والتطبيق"),
                     "text": (LIFECYCLE[6]["text"][0], LIFECYCLE[6]["text"][1])}),
]


def extend(guide: dict, lang: str) -> dict:
    i = 1 if lang == "ar" else 0
    steps = list(guide["getting_started"])
    for after in sorted(EXTRA_STEPS, reverse=True):
        new = [{"title": s[3] if i else s[0], "text": s[4] if i else s[1], "where": s[2]} for s in EXTRA_STEPS[after]]
        steps[after + 1:after + 1] = new
    guide["getting_started"] = steps
    stages = []
    for stage in guide["stages"]:
        if stage["key"] in STAGE_UPDATES:
            stage = {**stage, "text": STAGE_UPDATES[stage["key"]][i]}
        stages.append(stage)
        for after, new in NEW_STAGES:
            if after == stage["key"]:
                stages.append({"key": new["key"], "status": new["status"], "title": new["title"][i], "text": new["text"][i]})
    guide["stages"] = stages
    guide["lifecycle"] = [{"key": p["key"], "icon": p["icon"], "actor": p["actor"], "tab": p["tab"],
                           "title": p["title"][i], "text": p["text"][i]} for p in LIFECYCLE]
    guide["actors"] = {k: v[i] for k, v in ACTORS.items()}
    guide["task_flow"] = [{"key": k, "title": t[i], "who": w[i]} for k, t, w in TASK_FLOW]
    guide["task_loops"] = [loop[i] for loop in TASK_LOOPS]
    guide["layouts"] = {"simple": LAYOUT_SIMPLE, "expanded": LAYOUT_EXPANDED}
    guide["knowledge_loop"] = [k[i] for k in KNOWLEDGE_LOOP]
    guide["whats_new"] = [{"title": w[2] if i else w[0], "text": w[3] if i else w[1]} for w in WHATS_NEW]
    return guide
