"""The Technology step at the start of a project: the technology is suggested and confirmed before any analysis or
code, and the project's first output (a hello world built the right way) becomes its first version."""
import time
import uuid

import pytest

from app.core.config import settings
from app.execution.repo import git
from tests.test_analysis import project, wait_for_run  # noqa: F401  (fixture)
from tests.test_execution import simulated  # noqa: F401  (fixture)

API = "/api/v1"


@pytest.fixture()
def required(monkeypatch):
    monkeypatch.setattr(settings, "require_technology", True)


def wait_first(client, pid, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{API}/projects/{pid}/technology").json()
        if data["first"].get("status") in ("ready", "failed"):
            return data
        time.sleep(0.1)
    raise AssertionError(data)


def test_suggestions_come_from_the_idea():
    from types import SimpleNamespace
    from app.services import stacks
    mobile = SimpleNamespace(name="أسعار", description="تطبيق أندرويد يقارن الأسعار بدون إنترنت", brief={}, code_settings={})
    assert stacks.suggest(mobile)["preset"] == "flutter" and stacks.suggest(mobile)["by"] == "keywords"
    site = SimpleNamespace(name="Shop", description="A website where people browse a catalogue", brief={}, code_settings={})
    assert stacks.suggest(site)["preset"] == "web"
    vague = SimpleNamespace(name="X", description="Something nice", brief={}, code_settings={})
    assert stacks.suggest(vague)["by"] == "default"
    told = SimpleNamespace(name="X", description="Something", brief={}, code_settings={
        "suggested_stack": {"preset": "python", "reason": "An API for partners", "by": "product_strategist"}})
    assert stacks.suggest(told)["preset"] == "python" and stacks.suggest(told)["by"] == "product_strategist"
    from app.llm.simulation import _technology
    assert _technology("# Project: P\nتطبيق جوال للهاتف\n# Brief\n", True)["preset"] == "flutter"


def test_nothing_is_analysed_before_the_technology_then_the_first_version_is_made(client, project, required,  # noqa: F811
                                                                               simulated):  # noqa: F811
    pid = project["id"]
    blocked = client.post(f"{API}/projects/{pid}/requirements/R-2/analyze")
    assert blocked.status_code == 409 and "technology first" in blocked.text
    step = client.get(f"{API}/projects/{pid}/technology").json()
    assert step["chosen"]["preset"] == "" and step["required"] and not step["started"]
    assert step["suggestion"]["preset"] in ("web", "python", "flutter")

    chosen = client.put(f"{API}/projects/{pid}/technology", json={"preset": "python", "notes": "Standard library"})
    assert chosen.status_code == 200, chosen.text
    done = wait_first(client, pid)
    assert done["first"]["status"] == "ready", done["first"]
    assert done["started"] and done["first"]["version"]["name"] == "v1"
    deadline = time.monotonic() + 30
    while done["first"]["version"]["status"] == "building" and time.monotonic() < deadline:
        time.sleep(0.1)
        done = client.get(f"{API}/projects/{pid}/technology").json()
    assert done["first"]["version"]["status"] == "ready"
    from app.services import code_parts
    from app.db.session import SessionLocal
    from app.models.project import Project
    with SessionLocal() as db:
        repo = code_parts.code(db.get(Project, uuid.UUID(pid))).target
    files = git(["ls-tree", "-r", "--name-only", "v1"], repo).split()
    assert {"app/main.py", "tests/test_hello.py"} <= set(files)  # the first version is the hello world
    assert "E-Learning Platform" in git(["show", "v1:app/main.py"], repo)
    again = client.put(f"{API}/projects/{pid}/technology", json={"preset": "python"})
    assert again.status_code == 409  # already started: versions are made from Releases from now on
    analysed = client.post(f"{API}/projects/{pid}/requirements/R-2/analyze")
    assert analysed.status_code in (200, 202), analysed.text
    wait_for_run(client, analysed.json()["id"], timeout=60)  # (nothing may still run when the next test starts)


def test_the_flutter_hello_world_names_the_project_right_to_left():
    from types import SimpleNamespace
    from app.services import app_template
    p = SimpleNamespace(name='أسعار $1 "x"', machine_name="product-price", language="ar", description="فكرة\nالتطبيق")
    make, files, test = app_template._plan(p, {"key": "flutter", "label": "Flutter"})
    assert make[0][:2] == ["flutter", "create"] and test == ["flutter", "test"]
    main = files["lib/main.dart"]
    assert 'const appName = "أسعار \\$1 \\"x\\"";' in main and "TextDirection.rtl" in main and "فكرة التطبيق" in main
    assert "package:product_price/main.dart" in files["test/widget_test.dart"]
    web = app_template._plan(p, {"key": "web", "label": "Web"})[1]
    assert 'dir="rtl"' in web["web/index.html"] and "&quot;x&quot;" in web["web/index.html"]
