"""Testing rules: what the tests of a project must and must not do, by technology, topic and priority.

    tiers     basic < important < advanced < professional < legendary
    level     the project's testing level (analysis option `testing`, basic by default): every active rule of the
              project's technologies (and the general ones) up to that tier is given to the QA Engineer, the
              developers and the Tester
    platform  rules for every project (project_id None), kept by the platform; each project can override one (turn it
              off, move it to another tier, reword it) without touching the others, and add its own
    sources   platform (written with the platform), learned (proposed from what went wrong in a project's development:
              it waits as `proposed` until the owner accepts it), owner (added by a person)

Only the general rules and Flutter's are written so far; other technologies get theirs as the platform learns them.
"""
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.project import Project
from app.models.testing_rule import TestingRule
from app.services.audit import record_audit

TIERS = ("basic", "important", "advanced", "professional", "legendary")
TIER_LABELS = {"basic": "Basic", "important": "Important", "advanced": "Advanced", "professional": "Professional",
               "legendary": "Legendary"}
ROLES = ("developer", "tester", "qa")
STATUSES = ("active", "disabled", "proposed")

# (key, technology, category, tier, roles, text): written with the platform, from what went wrong in real projects
SEED = [
    ("general.main-path", "general", "Scope", "basic", [],
     "Test the main success path of each acceptance criterion; a failure test only where a criterion describes the failure."),
    ("general.no-network", "general", "Isolation", "basic", [],
     "Tests run without network: never call a real server or service; use the stand-in with the same interface."),
    ("general.ends", "general", "Isolation", "basic", [],
     "Every test ends on its own: every wait has a limit; close every server, thread or timer a test starts."),
    ("general.no-timing", "general", "Stability", "basic", [],
     "Never assert durations or speed (milliseconds, \"within N seconds\"): the sandbox is shared and slower."),
    ("general.likely-failure", "general", "Scope", "important", [],
     "Also test the most likely failure of each acceptance criterion (invalid input, the error message shown)."),
    ("general.edge-cases", "general", "Scope", "advanced", [],
     "Edge cases from the brief: empty values, limits (maximum length, zero, one), repeated actions."),
    ("general.regression", "general", "Scope", "professional", [],
     "A test for each bug fixed in the task, named after the bug, so it cannot come back unseen."),
    ("general.property", "general", "Scope", "legendary", [],
     "Property-style tests over many generated inputs for the core rules (validation, calculations)."),

    ("flutter.fake-clock", "flutter", "Widget tests", "basic", [],
     "Widget tests run on a fake clock: real asynchronous work (the SQLite database, files, real timers) never "
     "finishes inside testWidgets unless it runs in tester.runAsync(() async {...}); open the database there or before "
     "pumpWidget, and pass it in."),
    ("flutter.pump-and-settle", "flutter", "Widget tests", "basic", [],
     "Never call pumpAndSettle() without a short timeout: with a spinner or a repeating animation on screen it waits "
     "about 5 minutes. Use pump(const Duration(milliseconds: 300)), or pumpAndSettle(const Duration(milliseconds: 100), "
     "EnginePhase.sendSemanticsUpdate, const Duration(seconds: 5))."),
    ("flutter.finders", "flutter", "Widget tests", "basic", ["tester"],
     "Find widgets by their visible text or by keys that exist in the code under test (read it); never invent a Key."),
    ("flutter.one-widget-test", "flutter", "Widget tests", "basic", [],
     "One widget test per acceptance criterion: build the screen, act as the user, check what the user sees."),
    ("flutter.sqlite", "flutter", "Database", "important", ["developer", "tester"],
     "Test database code against a real in-memory SQLite (sqflite_common_ffi: sqfliteFfiInit(), "
     "databaseFactoryFfi, inMemoryDatabasePath), never a fake."),
    ("flutter.rtl", "flutter", "Layout", "important", [],
     "For an Arabic project, check once per new screen that it renders right-to-left (Directionality rtl)."),
    ("flutter.states", "flutter", "Screens", "advanced", [],
     "Each new screen's states: empty, loading, error and success, each shown with its message."),
    ("flutter.navigation", "flutter", "Screens", "advanced", [],
     "Navigation: the screen opens from where the flow says, and the back button behaves as specified (PopScope)."),
    ("flutter.sizes", "flutter", "Layout", "professional", [],
     "No overflow on a small (360x640) and a large screen, and with a larger text scale."),
    ("flutter.a11y", "flutter", "Accessibility", "professional", [],
     "Semantics labels on interactive widgets and touch targets of at least 48x48."),
    ("flutter.goldens", "flutter", "Visual", "legendary", [],
     "Golden (screenshot) tests for the key screens in light and dark mode, right-to-left."),
]


def rank(tier: str) -> int:
    return TIERS.index(tier) if tier in TIERS else 0


def ensure_seed(db: Session) -> None:
    """The platform's rules exist and follow the code (a project's overrides are its own rows: untouched)."""
    existing = {r.key: r for r in db.scalars(select(TestingRule).where(TestingRule.project_id.is_(None)))}
    for key, technology, category, tier, roles, text in SEED:
        row = existing.get(key)
        if row is None:
            db.add(TestingRule(key=key, technology=technology, category=category, tier=tier, roles=roles, text=text,
                               source="platform", status="active", created_by="platform"))
        elif row.source == "platform":
            row.technology, row.category, row.tier, row.roles, row.text = technology, category, tier, roles, text
    db.commit()


def technologies(project: Project) -> list[str]:
    """The project's technologies (its parts' stacks), and the general rules first."""
    from app.services import code_parts, stacks
    keys = []
    for p in code_parts.parts(project):
        stack = stacks.stack_of(project, p["name"])
        if stack and stack["key"] not in keys:
            keys.append(stack["key"])
    return ["general", *keys]


def _rules(db: Session, project: Project) -> list[dict]:
    """Every rule that concerns the project (platform rules with its overrides applied, and its own rules)."""
    ensure_seed(db)
    techs = technologies(project)
    platform = db.scalars(select(TestingRule).where(TestingRule.project_id.is_(None))).all()
    own = db.scalars(select(TestingRule).where(TestingRule.project_id == project.id)).all()
    overrides = {r.overrides_id: r for r in own if r.overrides_id}
    out = []
    for base in platform:
        if base.technology not in techs:
            continue
        o = overrides.get(base.id)
        out.append({"id": str(base.id), "key": base.key, "technology": base.technology, "category": base.category,
                    "tier": o.tier if o else base.tier, "text": o.text if o and o.text else base.text,
                    "roles": base.roles, "status": o.status if o else base.status, "source": base.source,
                    "overridden": bool(o), "platform_tier": base.tier, "evidence": base.evidence})
    for r in own:
        if r.overrides_id:
            continue
        out.append({"id": str(r.id), "key": None, "technology": r.technology, "category": r.category, "tier": r.tier,
                    "text": r.text, "roles": r.roles, "status": r.status, "source": r.source, "overridden": False,
                    "platform_tier": None, "evidence": r.evidence})
    order = {t: i for i, t in enumerate(techs)}
    return sorted(out, key=lambda r: (order.get(r["technology"], 99), rank(r["tier"]), r["category"], r["text"]))


def applied(db: Session, project: Project, role: str | None = None) -> list[dict]:
    """The rules the agents follow now: active, up to the project's level, for this role."""
    from app.services import testing_level
    level = rank(testing_level.level_of(project))
    return [r for r in _rules(db, project) if r["status"] == "active" and rank(r["tier"]) <= level
            and (role is None or not r["roles"] or role in r["roles"])]


def section(db: Session, project: Project, role: str) -> str:
    """The rules for an agent's context, by technology and topic."""
    rules = applied(db, project, role)
    if not rules:
        return ""
    from app.services import testing_level
    lines = [f"# Testing rules of this project (level {testing_level.level_of(project)}: follow every one; write no "
             f"tests beyond them)"]
    current = None
    for r in rules:
        head = f"{r['technology']} · {r['category']}" if r["category"] else r["technology"]
        if head != current:
            lines.append(f"## {head}")
            current = head
        lines.append(f"- {r['text']}")
    return "\n".join(lines) + "\n"


def view(db: Session, project: Project) -> dict:
    from app.services import testing_level
    level = testing_level.level_of(project)
    rules = _rules(db, project)
    for r in rules:
        r["applied"] = r["status"] == "active" and rank(r["tier"]) <= rank(level)
    return {"level": level, "tiers": [{"key": t, "label": TIER_LABELS[t]} for t in TIERS],
            "technologies": technologies(project), "rules": rules,
            "counts": {"applied": sum(1 for r in rules if r["applied"]), "all": len(rules),
                       "proposed": sum(1 for r in rules if r["status"] == "proposed")}}


# --- changing them (per project) ----------------------------------------------------------------------------------

def set_level(db: Session, project: Project, level: str, actor: str) -> dict:
    if level not in TIERS:
        raise HTTPException(status_code=422, detail=f"The level is one of {', '.join(TIERS)}")
    project.analysis_options = {**(project.analysis_options or {}), "testing": level}
    record_audit(db, actor=actor, action="testing_rules.level", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"level": level})
    db.commit()
    return view(db, project)


def _check(tier: str | None, status: str | None, text: str | None) -> None:
    if tier is not None and tier not in TIERS:
        raise HTTPException(status_code=422, detail=f"The tier is one of {', '.join(TIERS)}")
    if status is not None and status not in STATUSES:
        raise HTTPException(status_code=422, detail=f"The status is one of {', '.join(STATUSES)}")
    if text is not None and not text.strip():
        raise HTTPException(status_code=422, detail="Say what the rule asks")


def add(db: Session, project: Project, technology: str, category: str, tier: str, text: str, actor: str,
        source: str = "owner", status: str = "active", evidence: dict | None = None) -> dict:
    _check(tier, status, text)
    row = TestingRule(project_id=project.id, technology=(technology or "general").strip().lower()[:40],
                      category=(category or "").strip()[:80], tier=tier, text=text.strip(), roles=[], status=status,
                      source=source, evidence=evidence or {}, created_by=actor)
    db.add(row)
    record_audit(db, actor=actor, action="testing_rules.added", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"text": row.text, "tier": tier, "source": source})
    db.commit()
    return view(db, project)


def change(db: Session, project: Project, rule_id: uuid.UUID, actor: str, tier: str | None = None,
           text: str | None = None, status: str | None = None) -> dict:
    """A project rule is changed in place; a platform rule gets (or updates) this project's override."""
    _check(tier, status, text)
    row = db.get(TestingRule, rule_id)
    if row is None or (row.project_id not in (None, project.id)):
        raise HTTPException(status_code=404, detail="No such rule")
    if row.project_id is None:
        target = db.scalar(select(TestingRule).where(TestingRule.project_id == project.id,
                                                     TestingRule.overrides_id == row.id))
        if target is None:
            target = TestingRule(project_id=project.id, overrides_id=row.id, technology=row.technology,
                                 category=row.category, tier=row.tier, text="", roles=row.roles, status=row.status,
                                 source="owner", created_by=actor)
            db.add(target)
    else:
        target = row
    if tier is not None:
        target.tier = tier
    if text is not None:
        target.text = text.strip()
    if status is not None:
        target.status = status
    record_audit(db, actor=actor, action="testing_rules.changed", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"rule": str(rule_id), "tier": tier, "status": status,
                                               "text": text})
    db.commit()
    return view(db, project)


def reset(db: Session, project: Project, rule_id: uuid.UUID, actor: str) -> dict:
    """A platform rule back to the platform's version (the override removed); a project rule deleted."""
    row = db.get(TestingRule, rule_id)
    if row is None or (row.project_id not in (None, project.id)):
        raise HTTPException(status_code=404, detail="No such rule")
    if row.project_id is None:
        override = db.scalar(select(TestingRule).where(TestingRule.project_id == project.id,
                                                       TestingRule.overrides_id == row.id))
        if override is not None:
            db.delete(override)
    else:
        db.delete(row)
    record_audit(db, actor=actor, action="testing_rules.reset", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"rule": str(rule_id)})
    db.commit()
    return view(db, project)


def propose(db: Session, project: Project, technology: str, category: str, tier: str, text: str,
            evidence: dict) -> None:
    """A rule the platform learned from this project's development (waits for the owner as `proposed`); the same
    text is proposed once."""
    known = db.scalar(select(TestingRule).where(TestingRule.project_id == project.id, TestingRule.text == text.strip()))
    if known is None:
        add(db, project, technology, category, tier, text, "platform", source="learned", status="proposed",
            evidence=evidence)
