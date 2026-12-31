"""The project's testing level: how much testing the agents plan and write, everywhere in the platform.

    basic      (the default) the main success path of each acceptance criterion; a failure test only where a
               criterion describes one; few, short tests: fast and cheap in tokens
    standard   adds the most likely failure for each criterion
    thorough   every scenario, edge case and state

Applied to the QA Engineer (the scenarios of an analysis), the developers (the tests they write with their code), the
Tester (the independent tests after review) and the Build-first builder. Set in the project's analysis options
(`testing`); the old analysis-only `quality` level still turns the QA Engineer off ("off").

NO_HANG is for every agent that writes tests, whatever the level: tests must finish on their own.
"""
LEVELS = ("basic", "important", "advanced", "professional", "legendary")
DEFAULT = "basic"
LEGACY = {"standard": "important", "thorough": "advanced"}  # (the first names of the levels)
LABELS = {"basic": "Basic (fast, few tokens)", "important": "Important", "advanced": "Advanced",
          "professional": "Professional", "legendary": "Legendary (everything)"}

# what the QA Engineer of an analysis keeps (its existing levels in app/services/analysis.py QA_LEVELS)
ANALYSIS_QA = {"basic": "functional", "important": "light", "advanced": "full", "professional": "full",
               "legendary": "full"}

DEVELOPER = {
    "basic": ("Write only basic tests: one test for the main success path of each acceptance criterion, and a failure "
              "test only where a criterion describes the failure. No edge cases, performance, layout or styling "
              "details, no tests of code you did not change. Keep test files short."),
    "important": ("Write tests for the main success path of each acceptance criterion and its most likely failure. "
                  "No performance tests and no tests of code you did not change."),
    "advanced": "", "professional": "", "legendary": "",
}

TESTER = {
    "basic": ("Testing level: basic. Write at most 3 short independent tests: the main success path of the most "
              "important acceptance criteria (one each), and a failure test only where a criterion describes the "
              "failure. Do not test layout, styling, sizes, performance or accessibility details, and do not repeat "
              "what the developer's tests already show."),
    "important": ("Testing level: important. Write at most 6 independent tests: the main success path of each "
                  "acceptance criterion and its most likely failure. No performance or styling details."),
    "advanced": "Testing level: advanced. Write at most 10 independent tests, following the testing rules.",
    "professional": "", "legendary": "",
}

NO_HANG = """
- Tests must finish on their own (each test is stopped after about a minute): every wait has a limit, and nothing
  waits for an event that may never come. There is no network: never call a real server or service in a test (use
  the stand-in). Under a fake clock (widget tests, fake timers), real work (a database, files, real timers) never
  finishes: run it outside the fake clock or use a fake. Close every server, thread or timer a test starts.
- Never assert how long something takes (milliseconds, "within N seconds", speed or performance limits): tests run in
  a shared, slower sandbox, so such checks fail at random and waste a round. Test what happens, not how fast.""".strip()


def level_of(project) -> str:
    value = (getattr(project, "analysis_options", None) or {}).get("testing")
    value = LEGACY.get(value, value)
    return value if value in LEVELS else DEFAULT


def developer_section(project, db=None) -> str:
    text = DEVELOPER[level_of(project)]
    head = f"# Testing level chosen by the owner: {level_of(project)}\n{text}\n" if text else ""
    return head + _rules(project, db, "developer")


def tester_section(project, db=None) -> str:
    text = TESTER[level_of(project)]
    return (f"\n# {text}\n" if text else "") + _rules(project, db, "tester")


def qa_section(project, db=None) -> str:
    return _rules(project, db, "qa")


def _rules(project, db, role: str) -> str:
    """The project's testing rules up to its level (app/services/testing_rules.py)."""
    if db is None:
        return ""
    from app.services import testing_rules
    try:
        return "\n" + testing_rules.section(db, project, role)
    except Exception:  # noqa: BLE001  (the rules must not stop an agent)
        import logging
        logging.getLogger(__name__).exception("Testing rules of %s were not read", getattr(project, "id", None))
        return ""
