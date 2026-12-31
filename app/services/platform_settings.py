"""Simulation failure scenarios: how often simulated agents fail on purpose, to watch every recovery path.

Each scenario is a percentage (0 = never, 100 = every time it applies). A scenario fails only the first attempt of
what it targets, so the platform's recovery can be seen succeeding: the repair attempt, the developer's retry, the
review round, the bug-fix round.
"""
import random
import time

from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.setting import AppSetting

KEY = "simulation_scenarios"
SCENARIOS = {  # key: (English label, Arabic label, what you will see)
    "invalid_output": ("Invalid agent output", "مخرج غير صالح من الوكيل",
                       "An agent's first answer does not match its schema; the runner asks it to repair."),
    "refusal": ("Agent refusal", "رفض الوكيل",
                "An agent declines; its step fails and the run can be resumed."),
    "dev_test_failure": ("Developer's tests fail", "فشل اختبارات المطور",
                         "The developer's own tests fail first; it gets the output and fixes the code."),
    "review_finding": ("Security finding in review", "ملاحظة أمنية في المراجعة",
                       "The developer adds an eval(); the Security Reviewer sends the change back."),
    "tester_bug": ("Bug found by the Tester", "خطأ يكتشفه المختبر",
                   "The developer misses one acceptance criterion; the Tester's independent tests open a bug."),
}
_cache: dict = {}


def scenarios(refresh: bool = False) -> dict[str, int]:
    if not refresh and _cache.get("at", 0) > time.monotonic() - 3:
        return _cache["value"]
    with SessionLocal() as db:
        row = db.get(AppSetting, KEY)
        value = {k: int((row.value if row else {}).get(k, 0)) for k in SCENARIOS}
    _cache.update(at=time.monotonic(), value=value)
    return value


def save(db: Session, values: dict[str, int], actor: str) -> dict[str, int]:
    clean = {k: max(0, min(100, int(values.get(k, 0)))) for k in SCENARIOS}
    row = db.get(AppSetting, KEY)
    if row is None:
        db.add(AppSetting(key=KEY, value=clean, updated_by=actor))
    else:
        row.value, row.updated_by = clean, actor
    db.commit()
    _cache.clear()
    return clean


def roll(name: str) -> bool:
    percent = scenarios().get(name, 0)
    return percent >= 100 or (percent > 0 and random.random() * 100 < percent)
