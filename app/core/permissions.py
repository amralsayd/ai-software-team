"""The permission catalogue and the built-in roles (also seeded by migration 0015)."""

PERMISSIONS = {  # key: (English, Arabic)
    "project.view": ("View the project: requirements, backlog, board, reports, history", "عرض المشروع: المتطلبات والـ Backlog واللوحة والتقارير والسجل"),
    "project.edit": ("Edit the project: brief, links, images, archive, import refresh", "تعديل المشروع: الوصف والروابط والصور والأرشفة وتحديث الاستيراد"),
    "members.manage": ("Manage the project's members and their roles", "إدارة أعضاء المشروع وأدوارهم"),
    "requirements.edit": ("Add and edit requirements", "إضافة المتطلبات وتعديلها"),
    "agents.run": ("Run agents: idea and requirement analysis, deliverables, development, reviews, tests, UX revision",
                   "تشغيل الوكلاء: تحليل الفكرة والمتطلبات والمخرجات والتطوير والمراجعة والاختبار ومراجعة UX"),
    "approvals.decide": ("Decide approvals: idea, analysis, sprint plan, UX revision", "اتخاذ قرارات الاعتماد: الفكرة والتحليل وخطة السبرنت ومراجعة UX"),
    "sprints.manage": ("Plan, start and complete sprints", "تخطيط السبرنتات وبدؤها وإنهاؤها"),
    "tasks.move": ("Move tasks on the board", "نقل المهام على اللوحة"),
    "releases.manage": ("Prepare releases and refresh their checks", "تجهيز الإصدارات وتحديث فحوصها"),
    "releases.approve": ("Approve the push, pull request and merge of a release", "اعتماد رفع الإصدار والـ Pull Request والدمج"),
    "skills.manage": ("Manage the project's agent skills", "إدارة مهارات الوكلاء في المشروع"),
}
ALL = list(PERMISSIONS)

BUILTIN_ROLES = [
    ("owner", "Owner", "Full control of the project, its members and its releases.", ALL),
    ("manager", "Manager", "Runs the project day to day: everything except members and release approval.",
     [p for p in ALL if p not in ("members.manage", "releases.approve")]),
    ("analyst", "Analyst", "Shapes the product: requirements, agent analyses and their approval.",
     ["project.view", "requirements.edit", "agents.run", "approvals.decide"]),
    ("developer", "Developer", "Builds: runs development agents and moves tasks.", ["project.view", "agents.run", "tasks.move"]),
    ("viewer", "Viewer", "Reads everything, changes nothing.", ["project.view"]),
]
ROLE_NAMES_AR = {"owner": "مالك", "manager": "مدير", "analyst": "محلل", "developer": "مطور", "viewer": "مشاهد"}
