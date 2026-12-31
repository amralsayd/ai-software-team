"""The optional Graphic Designer: suggested for tasks that need graphics, run only on request, variants in SVG, PNG
and animated GIF, the owner selects one, and it goes into the task's repository folder."""
import time
import uuid

import pytest

from app.agents.design_specs import GraphicDesignOutput, check_design
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_analysis import wait_for_run

API = "/api/v1"


@pytest.fixture()
def simulated():
    set_provider_override(SimulationProvider())
    yield
    set_provider_override(None)


def wait_graphics(client, project, key, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{API}/projects/{project['id']}/tasks/{key}/graphics").json()
        if data["runs"] and data["runs"][0]["status"] not in ("queued", "running"):
            return data
        time.sleep(0.1)
    raise AssertionError(data)


def test_graphic_designer_on_request_with_selection(client, simulated):
    project = client.post(f"{API}/projects", json={"name": "Price Scan", "skip_inception": True}).json()
    pid = project["id"]
    client.post(f"{API}/projects/{pid}/requirements", json={"title": "Brand logo", "description": "A logo and app icon"})
    run = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    tasks = [t for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"]]
    key = next(t["key"] for t in tasks if "logo" in t["title"].lower())

    data = client.get(f"{API}/projects/{pid}/tasks/{key}/graphics").json()
    assert data["enabled"] is False and data["suggestion"]["suggested"] and data["suggestion"]["by"] == "task_text"
    body = {"kind": "animation", "formats": ["svg", "png", "gif"], "variants": 2, "notes": "Friendly, blue"}
    assert client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json=body).status_code == 409  # off by default

    client.patch(f"{API}/projects/{pid}", json={"analysis_options": {"graphic_designer": True}})
    response = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json=body)
    assert response.status_code == 202, response.text
    data = wait_graphics(client, project, key)
    run = data["runs"][0]
    assert run["status"] == "completed", run
    assert run["request"]["formats"] == ["svg", "png", "gif"] and len(run["assets"]) == 2
    assert all(a["status"] == "proposed" and a["formats"] == ["gif", "png", "svg"] for a in run["assets"])
    first, second = run["assets"]
    png = client.get(f"{API}/design-assets/{first['id']}/file", params={"format": "png"})
    assert png.status_code == 200 and png.content.startswith(b"\x89PNG")
    gif = client.get(f"{API}/design-assets/{first['id']}/file", params={"format": "gif"})
    assert gif.content.startswith(b"GIF89a") and gif.headers["content-type"] == "image/gif"
    svg = client.get(f"{API}/design-assets/{first['id']}/file")
    assert svg.headers["content-type"].startswith("image/svg+xml") and "default-src 'none'" in svg.headers["content-security-policy"]
    console = client.get(f"{API}/workflow-runs/{run['id']}/console").json()["lines"]
    assert any("variant(s) ready" in l["text"] for l in console)

    # the owner chooses; the choice goes into the task's repository folder
    assert client.post(f"{API}/design-assets/{first['id']}/select").json()["status"] == "selected"
    client.post(f"{API}/design-assets/{second['id']}/select")
    data = client.get(f"{API}/projects/{pid}/tasks/{key}/graphics").json()
    statuses = {a["id"]: a["status"] for a in data["runs"][0]["assets"]}
    assert statuses == {first["id"]: "not_selected", second["id"]: "selected"}  # one choice per task
    paths = data["selected"][0]["repo_paths"]
    assert paths and all(p.startswith(f"assets/design/{key}/") for p in paths)

    # the backlog shows what is attached to the task
    attached = next(t for f in client.get(f"{API}/projects/{pid}/backlog").json() for st in f["stories"]
                    for t in st["tasks"] if t["key"] == key)
    assert [a["id"] for a in attached["attachments"]] == [second["id"]] and attached["attachments"][0]["preview"] == "png"
    assert attached["design_variants"] == 0 and attached["execution"] is None

    # improve the chosen design with notes: revised versions of it, waiting for the owner's choice
    assert client.post(f"{API}/design-assets/{second['id']}/improve", json={"feedback": ""}).status_code == 422
    improved = client.post(f"{API}/design-assets/{second['id']}/improve", json={"feedback": "Thicker outline", "variants": 2})
    assert improved.status_code == 202, improved.text
    data = wait_graphics(client, project, key)
    latest = data["runs"][0]
    assert latest["status"] == "completed" and latest["request"]["base_asset_id"] == second["id"]
    assert latest["request"]["feedback"] == "Thicker outline" and latest["request"]["formats"] == ["svg", "png", "gif"]
    assert [a["name"] for a in latest["assets"]] == [f"{second['name']} – revision 1", f"{second['name']} – revision 2"]
    message = client.get(f"{API}/agent-runs/{latest['steps'][0]['agent_run_id']}").json()["attempts"][0]["user_message"]
    assert f"# Improve this existing design: “{second['name']}”" in message and "<svg" in message
    assert "# What the owner wants changed (apply all of it)\nThicker outline" in message
    attached = next(t for f in client.get(f"{API}/projects/{pid}/backlog").json() for st in f["stories"]
                    for t in st["tasks"] if t["key"] == key)
    assert attached["design_variants"] == 2 and len(attached["attachments"]) == 1  # the earlier choice stays until a new one

    from app.db.session import SessionLocal
    from app.models.backlog import Task
    from app.services import graphics

    class FakeWorkspace:
        def __init__(self):
            self.files = {}

        def write_bytes(self, path, data):
            self.files[path] = data

    with SessionLocal() as db:
        task = db.query(Task).filter(Task.project_id == project["id"], Task.key == key).one()
        ws = FakeWorkspace()
        assert sorted(graphics.inject(db, task, ws)) == sorted(paths)
        assert any(p.endswith(".svg") and ws.files[p].startswith(b"<svg") for p in paths)


def test_unsafe_or_broken_svg_is_refused():
    out = GraphicDesignOutput.model_validate({"usage_notes": [], "variants": [
        {"name": "A", "concept": "c", "palette": [], "animation_frames": [],
         "svg": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><script>alert(1)</script></svg>'},
        {"name": "B", "concept": "c", "palette": [], "animation_frames": [], "svg": '<svg viewBox="0 0 10 10"><image href="http://x/y.png"/></svg>'},
        {"name": "C", "concept": "c", "palette": [], "animation_frames": [], "svg": "<svg><rect></svg>"}]})
    problems = check_design(out, variants=2, animated=True)
    assert "Give exactly 2 variant(s); you gave 3" in problems
    assert any("no scripts" in p for p in problems) and any("external" in p for p in problems)
    assert any("not well-formed" in p for p in problems) and any("needs 6 to 16 frames" in p for p in problems)


def wait_all(client, project, key, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{API}/projects/{project['id']}/tasks/{key}/graphics").json()
        if data["runs"] and all(r["status"] not in ("queued", "running") for r in data["runs"]):
            return data
        time.sleep(0.1)
    raise AssertionError(data)


def test_ux_and_ui_designers_suggested_by_task_type(client, simulated):
    project = client.post(f"{API}/projects", json={"name": "Shop", "skip_inception": True,
                                                   "analysis_options": {"task_ux_designer": True, "ui_designer": True}}).json()
    pid = project["id"]
    client.post(f"{API}/projects/{pid}/requirements", json={"title": "Checkout", "description": "Pay for the basket"})
    run = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    tasks = [t for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"]]
    frontend = next(t for t in tasks if t["type"] == "frontend")
    backend = next(t for t in tasks if t["type"] == "backend")
    assert "ui_designer" in frontend["design_roles"] and "ui_designer" not in backend["design_roles"]
    key = frontend["key"]
    roles = client.get(f"{API}/projects/{pid}/tasks/{key}/graphics").json()["roles"]
    assert {k: roles["ui_designer"][k] for k in ("label", "enabled", "suggested", "by", "reason")} == {
        "label": "UI Designer", "enabled": True, "suggested": True, "by": "task_type", "reason": "A frontend task: it has screens"}
    assert roles["graphic_designer"]["enabled"] is False

    # the owner asks for the UX first, then lets the platform ask the suggested roles
    client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={"role": "task_ux_designer", "variants": 2})
    data = wait_all(client, project, key)
    ux = data["runs"][0]["assets"]
    assert [a["role"] for a in ux] == ["task_ux_designer"] * 2 and ux[0]["formats"] == ["md", "svg"]
    md = client.get(f"{API}/design-assets/{ux[0]['id']}/file", params={"format": "md"}).text
    assert "## Flow" in md and "## States" in md
    assert client.get(f"{API}/design-assets/{ux[0]['id']}/file", params={"format": "svg"}).text.startswith("<svg")
    client.post(f"{API}/design-assets/{ux[0]['id']}/select")

    asked = client.post(f"{API}/projects/{pid}/tasks/{key}/design/suggested").json()
    assert "ui_designer" in [s["role"] for s in asked["started"]]
    data = wait_all(client, project, key)
    ui_run = next(r for r in data["runs"] if r["request"]["role"] == "ui_designer")
    ui = ui_run["assets"]
    assert len(ui) == 2 and ui[0]["formats"] == ["desktop.png", "html", "md", "mobile.png"]  # with screenshots
    from io import BytesIO

    from PIL import Image
    shots = {f: Image.open(BytesIO(client.get(f"{API}/design-assets/{ui[0]['id']}/file", params={"format": f}).content))
             for f in ("desktop.png", "mobile.png")}
    assert shots["desktop.png"].width == 1280 and shots["mobile.png"].width == 390 * 2  # mobile at 2x
    # a mockup made before screenshots existed gets them when first asked for
    from app.db.session import SessionLocal
    from app.models.design import DesignAsset
    with SessionLocal() as db:
        old = db.get(DesignAsset, uuid.UUID(ui[1]["id"]))
        old.files = {k: v for k, v in old.files.items() if not k.endswith(".png")}
        db.commit()
    lazy = client.get(f"{API}/design-assets/{ui[1]['id']}/file", params={"format": "mobile.png"})
    assert lazy.status_code == 200 and lazy.content.startswith(b"\x89PNG")
    with SessionLocal() as db:
        assert {"desktop.png", "mobile.png"} <= set(db.get(DesignAsset, uuid.UUID(ui[1]["id"])).files)
    page = client.get(f"{API}/design-assets/{ui[0]['id']}/file", params={"format": "html"})
    assert page.headers["content-type"].startswith("text/html") and "sandbox" in page.headers["content-security-policy"]
    assert "<section class=\"ui-screen\">" in page.text and "<script" not in page.text
    message = client.get(f"{API}/agent-runs/{ui_run['steps'][0]['agent_run_id']}").json()["attempts"][0]["user_message"]
    assert "# The UX for this task from the UX Designer (task) (chosen by the owner)" in message and "## Flow" in message

    # one choice per role: choosing a UI keeps the chosen UX
    client.post(f"{API}/design-assets/{ui[1]['id']}/select")
    selected = client.get(f"{API}/projects/{pid}/tasks/{key}/graphics").json()["selected"]
    assert {s["role"] for s in selected} == {"task_ux_designer", "ui_designer"}
    paths = [p for s in selected for p in s["repo_paths"]]
    assert any(p.startswith(f"assets/design/{key}/ux/") for p in paths) and any(p.startswith(f"assets/design/{key}/ui/") for p in paths)
    task = next(t for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"] if t["key"] == key)
    assert {a["role"] for a in task["attachments"]} == {"task_ux_designer", "ui_designer"}
    assert {a["role"]: a["preview"] for a in task["attachments"]} == {"task_ux_designer": "svg", "ui_designer": "desktop.png"}
    assert any(p.endswith(".desktop.png") for p in paths)  # the screenshots go to the repository with the mockup

    # improving a UI variant goes back to the UI Designer
    improved = client.post(f"{API}/design-assets/{ui[1]['id']}/improve", json={"feedback": "Larger buttons", "variants": 1}).json()
    assert improved["steps"][0]["agent_key"] == "ui_designer"
    wait_all(client, project, key)


def test_unsafe_ui_html_is_refused():
    from app.agents.design_specs import UiDesignOutput, check_ui
    screen = lambda html: {"name": "S", "purpose": "p", "html": html, "responsive": [], "states": []}  # noqa: E731
    out = UiDesignOutput.model_validate({"notes": [], "variants": [
        {"name": "A", "concept": "c", "palette": [], "typography": "t", "screens": [screen("<div onclick='x()'>a</div>")]},
        {"name": "B", "concept": "c", "palette": [], "typography": "t", "screens": [screen('<img src="https://x/y.png">')]},
        {"name": "C", "concept": "c", "palette": [], "typography": "t", "screens": []}]})
    problems = check_ui(out, 3)
    assert any("no scripts" in p for p in problems) and any("external" in p for p in problems)
    assert any("at least one screen" in p for p in problems)


def test_preview_and_edit_the_inputs_before_running(client, simulated):
    project = client.post(f"{API}/projects", json={"name": "Preview", "skip_inception": True,
                                                   "analysis_options": {"graphic_designer": True, "ui_designer": True}}).json()
    pid = project["id"]
    client.post(f"{API}/projects/{pid}/requirements", json={"title": "Brand logo", "description": "A logo"})
    run = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    key = next(t["key"] for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"]
               for t in s["tasks"] if t["type"] == "frontend")

    body = {"role": "graphic_designer", "kind": "icon", "variants": 2, "notes": "Rounded, friendly"}
    preview = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics/preview", json=body).json()
    assert preview["agent"] == "Graphic Designer" and "standalone SVG" in preview["system_prompt"]
    assert f"# Task {key}:" in preview["user_message"] and "Kind: icon" in preview["user_message"]
    assert "Rounded, friendly" in preview["user_message"] and preview["model"]["provider"]
    assert client.get(f"{API}/projects/{pid}/tasks/{key}/graphics").json()["runs"] == []  # nothing ran

    edited = preview["user_message"] + "\n\n# Added by the owner\nUse a shopping-cart shape. EDITED-BY-OWNER"
    assert client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={**body, "context_override": "  "}).status_code == 422
    response = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={**body, "context_override": edited})
    assert response.status_code == 202, response.text
    data = wait_graphics(client, project, key)
    attempt = client.get(f"{API}/agent-runs/{data['runs'][0]['steps'][0]['agent_run_id']}").json()["attempts"][0]
    assert attempt["user_message"] == edited  # the agent received exactly the edited inputs
    assert len(data["runs"][0]["assets"]) == 2

    # improving: the preview shows the design being improved and the notes
    asset = data["runs"][0]["assets"][0]
    improve = client.post(f"{API}/design-assets/{asset['id']}/improve/preview", json={"feedback": "More contrast"}).json()
    assert f"# Improve this existing design: “{asset['name']}”" in improve["user_message"] and "<svg" in improve["user_message"]
    assert "More contrast" in improve["user_message"] and improve["request"]["base_name"] == asset["name"]
    done = client.post(f"{API}/design-assets/{asset['id']}/improve",
                       json={"feedback": "More contrast", "variants": 1, "context_override": improve["user_message"] + "\nOWNER-NOTE"})
    assert done.status_code == 202
    data = wait_graphics(client, project, key)
    attempt = client.get(f"{API}/agent-runs/{data['runs'][0]['steps'][0]['agent_run_id']}").json()["attempts"][0]
    assert attempt["user_message"].endswith("OWNER-NOTE")


def test_stop_clear_and_remove(client):
    from app.services import graphics
    from tests.test_analysis_queue import Gated
    gated = Gated()
    gated.gate.set()
    set_provider_override(gated)
    try:
        project = client.post(f"{API}/projects", json={"name": "Clear", "skip_inception": True,
                                                       "analysis_options": {"graphic_designer": True}}).json()
        pid = project["id"]
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "Brand logo", "description": "A logo"})
        run = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
        client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
        key = next(t["key"] for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"]
                   for t in s["tasks"] if t["type"] == "frontend")

        # stop: the agent is held while it works; Stop ends the run
        gated.gate.clear()
        started = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={"kind": "logo", "variants": 2}).json()
        deadline = time.monotonic() + 10
        while client.get(f"{API}/projects/{pid}/tasks/{key}/graphics").json()["runs"][0]["status"] != "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert client.delete(f"{API}/design-runs/{started['id']}").status_code == 409  # still working
        stopped = client.post(f"{API}/workflow-runs/{started['id']}/stop")
        assert stopped.status_code == 202, stopped.text
        gated.gate.set()
        data = wait_graphics(client, project, key)
        assert data["runs"][0]["status"] == "failed" and "Stopped by" in data["runs"][0]["error"] and not data["runs"][0]["assets"]
        cleared = client.delete(f"{API}/design-runs/{started['id']}").json()  # an empty, stopped run can be cleared
        assert cleared["status"] == "cleared" and cleared["cleared"]["variants"] == 0
        assert client.get(f"{API}/projects/{pid}/tasks/{key}/graphics").json()["runs"] == []

        # remove one useless variant, choose another, then clear the run (the chosen one needs confirmation)
        client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={"kind": "logo", "variants": 3})
        run = wait_graphics(client, project, key)["runs"][0]
        useless, keep, other = run["assets"]
        from app.db.session import SessionLocal
        from app.models.design import DesignAsset
        with SessionLocal() as db:
            path = graphics.asset_path(db.get(DesignAsset, uuid.UUID(useless["id"])), "svg")
        assert path.exists()
        assert client.delete(f"{API}/design-assets/{useless['id']}").status_code == 204
        assert not path.exists()
        client.post(f"{API}/design-assets/{keep['id']}/select")
        assert client.delete(f"{API}/design-assets/{keep['id']}").status_code == 409
        assert client.delete(f"{API}/design-runs/{run['id']}").status_code == 409
        assert client.delete(f"{API}/design-runs/{run['id']}", params={"force": True}).json()["cleared"]["variants"] == 2
        data = client.get(f"{API}/projects/{pid}/tasks/{key}/graphics").json()
        assert data["runs"] == [] and data["selected"] == []
        console = client.get(f"{API}/workflow-runs/{run['id']}/console").json()["lines"]
        assert "Results cleared by" in console[-1]["text"]
    finally:
        gated.gate.set()
        set_provider_override(None)
