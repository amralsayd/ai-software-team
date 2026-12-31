import io
import re
import time
import zipfile

import pytest
from openpyxl import load_workbook

from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests import analysis_fixtures as fx
from tests.test_analysis import wait_for_run
from tests.test_history_models_deliverables import wait_for_job
from tests.test_inception import wait_inception

API = "/api/v1"
ARABIC = re.compile(r"[؀-ۿ]")
BRIEF = {"problem": "تتعارض حجوزات قاعات التدريب لأن الحجز يتم بالبريد الإلكتروني",
         "target_users": "الموظفون، منسقو التدريب",
         "goals": ["يحجز الموظف قاعة تدريب في أقل من دقيقة", "يرى المنسق كل الحجوزات في تقويم واحد"],
         "examples": ["يحجز أحمد قاعة لورشة عمل يوم الأحد فيصله تأكيد فوري"]}


@pytest.fixture()
def simulated():
    set_provider_override(SimulationProvider(model="claude-opus-5-5"))
    yield
    set_provider_override(None)


def arabic_project(client):
    response = client.post(f"{API}/projects", json={"name": "منصة حجز القاعات", "language": "ar", "brief": BRIEF,
                                                    "description": "يحجز الموظفون قاعات التدريب إلكترونياً بدلاً من البريد"})
    assert response.status_code == 201, response.text
    return response.json()


def test_arabic_project_end_to_end_in_simulation(client, simulated):
    project = arabic_project(client)
    assert project["language"] == "ar"
    client.post(f"{API}/projects/{project['id']}/inception/analyze")
    data = wait_inception(client, project["id"])
    assert ARABIC.search(data["outputs"]["idea_analyst"]["summary"])
    assert data["outputs"]["idea_analyst"]["target_segments"] == ["الموظفون", "منسقو التدريب"]
    idea_report = client.get(f"{API}/reports/{data['latest_run']['report_id']}").text
    assert idea_report.startswith("# تحليل الفكرة — منصة حجز القاعات")
    assert "> الوكيل: **محلل الفكرة**" in idea_report

    decision = client.post(f"{API}/approvals/{data['latest_run']['approval_id']}/decision", json={"decision": "approve"}).json()
    assert decision["created_requirements"] == ["R-1", "R-2"]
    response = client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze")
    run = wait_for_run(client, response.json()["id"])
    assert run["status"] == "awaiting_approval" and not any(s["warnings"] for s in run["steps"])

    story = client.get(f"{API}/projects/{project['id']}/requirements/R-1/analysis").json()["backlog"][0]["stories"][0]
    assert story["as_a"] == "موظف" and ARABIC.search(story["acceptance_criteria"][0]["text"])
    concepts = [c["name"] for c in client.get(f"{API}/projects/{project['id']}/concepts").json()]
    assert "قاعة" in concepts and "يحجز" not in concepts  # verbs are not concepts

    report = client.get(f"{API}/reports/{run['report_id']}").text
    for heading in ("# تقرير التحليل — R-1", "## الملخص", "## قائمة العمل (Backlog)", "## التصميم التقني", "## خطة التنفيذ",
                    "> الوكيل: **مالك المنتج** · النموذج `claude-opus-5-5` · الجهد high · **محاكاة**", "(ضروري)"):
        assert heading in report
    assert "## Summary" not in report
    brief = client.get(f"{API}/projects/{project['id']}/tasks/{story['tasks'][1]['key']}/brief").text
    assert brief.startswith("# موجز المهمة — ") and "**: بصفتي موظف، أريد" in brief and "## تعريف الإنجاز" in brief

    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    job = client.post(f"{API}/projects/{project['id']}/requirements/R-1/deliverables").json()
    job = wait_for_job(client, job["job_run_id"])
    assert job["status"] == "completed", [(d["type"], d["error"]) for d in job["deliverables"]]
    files = {d["type"]: d for d in job["deliverables"]}

    def fetch(kind, name):
        return client.get(f"{API}/deliverables/{files[kind]['id']}/files/{name}")

    workbook = load_workbook(io.BytesIO(fetch("excel_workbook", "R-1-analysis.xlsx").content))
    assert workbook.sheetnames[:3] == ["نظرة عامة", "القصص", "معايير القبول"]
    assert workbook["القصص"].sheet_view.rightToLeft and workbook["المهام"]["A1"].value == "المهمة"
    assert workbook["نظرة عامة"]["A1"].value == "المتطلب"
    assert fetch("diagrams", "diagrams.md").text.startswith("# المخططات — R-1")
    flows = fetch("screen_flows", "screen-flows.md").text
    assert flows.startswith("# تدفقات الشاشات — ") and "| الشاشة | الغرض | العناصر الرئيسية |" in flows and "بصفتي موظف" in flows
    assert '<html lang="ar" dir="rtl">' in fetch("html_prototype", "index.html").text
    assert fetch("integration_guide", "R-1-integration-guide.md").text.startswith("# دليل التكامل")


def test_agents_are_told_to_write_in_the_project_language(client):
    provider = FakeProvider(fx.all_responses())
    set_provider_override(provider)
    try:
        for name, language in (("Arabic project", "ar"), ("English project", "en")):
            project = client.post(f"{API}/projects", json={"name": name, "language": language}).json()
            client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Online exams", "description": "Learners take exams"})
            client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Resume", "description": "Resume an exam"})
            wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/R-2/analyze").json()["id"])
    finally:
        set_provider_override(None)
    contexts = [c["user"] for c in provider.calls]
    assert contexts[0].startswith("# Output language: Arabic (العربية).")
    assert contexts[6].startswith("# Output language: English.")
    assert "output language stated at the top of the context" in provider.calls[0]["system"]


def test_english_reports_are_unchanged(client, simulated):
    project = client.post(f"{API}/projects", json={"name": "English one"}).json()
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Submit leave", "description": "Employees submit leave"})
    run = wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze").json()["id"])
    report = client.get(f"{API}/reports/{run['report_id']}").text
    assert "## Summary" in report and "الملخص" not in report


def test_guide_in_arabic(client):
    guide = client.get(f"{API}/guide", params={"lang": "ar"}).json()
    assert guide["title"] == "كيف يعمل ai-software-team لمشاريعك"
    assert guide["getting_started"][0]["title"] == "أنشئ المشروع مع وصفه"
    assert guide["stages"][0]["title"] == "تحليل الفكرة"
    assert [a["name"] for a in guide["agents"]][:5] == ["محلل الفكرة", "باحث السوق", "خبير استراتيجية المنتج", "مصمم رحلة المستخدم",
                                                          "مالك المنتج"]
    assert ARABIC.search(guide["faq"][0]["q"]) and ARABIC.search(guide["deliverables"][0]["title"])
    assert client.get(f"{API}/guide").json()["title"] == "How ai-software-team works for your projects"


def test_arabic_example_project(client):
    response = client.post(f"{API}/projects/examples/arabic-leave-portal")
    assert response.status_code == 202
    project = response.json()
    assert project["name"] == "بوابة طلبات الإجازات" and project["language"] == "ar"
    deadline = time.monotonic() + 20
    while True:
        requirements = {r["key"]: r for r in client.get(f"{API}/projects/{project['id']}/requirements").json()}
        if requirements.get("R-1", {}).get("analysis_status") == "awaiting_approval":
            break
        assert time.monotonic() < deadline, requirements
        time.sleep(0.1)
    assert [requirements[k]["title"] for k in ("R-1", "R-2", "R-3", "R-4")] == [
        "تقديم طلب إجازة", "اعتماد المدير للطلب", "رصيد الإجازات المحدَّث", "تقويم إجازات الفريق"]
    assert client.get(f"{API}/projects/{project['id']}").json()["inception_status"] == "approved"
    detail = client.get(f"{API}/projects/{project['id']}/requirements/R-1/analysis").json()
    assert not any(s["warnings"] for s in detail["latest_run"]["steps"])
    assert all(s["simulated"] for s in detail["latest_run"]["steps"])
    stories = detail["backlog"][0]["stories"]
    assert [s["title"] for s in stories] == ["تقديم طلب إجازة", "إلغاء طلب معلّق"]
    assert sum(len(s["tasks"]) for s in stories) == 7
    concepts = {c["name"] for c in client.get(f"{API}/projects/{project['id']}/concepts").json()}
    assert {"طلب إجازة", "رصيد الإجازات", "المدير المباشر", "يوم عمل"} <= concepts
    graph = client.get(f"{API}/projects/{project['id']}/knowledge-graph").json()
    keys = {n["id"]: n["key"] for n in graph["nodes"]}
    assert ("R-1", "R-3", "depends_on") in {(keys.get(e["source"]), keys.get(e["target"]), e["relation"]) for e in graph["edges"]}

    assert client.post(f"{API}/projects/examples/arabic-leave-portal").status_code == 409
    assert client.post(f"{API}/projects/examples/unknown").status_code == 404


def test_example_provider_is_not_selectable(client):
    project = client.post(f"{API}/projects", json={"name": "Plain project"}).json()
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Some task", "description": "Something to do"})
    bad = {"models": {"default": {"provider": "example", "model": "arabic-leave-portal|claude-opus-5-5"}}}
    response = client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze", json=bad)
    assert response.status_code == 422 and "internal" in response.json()["detail"]


def test_arabic_text_helpers():
    from app.i18n import localize_markdown
    from app.llm import simulation_ar as ar

    assert ar.role("يرى المنسق كل الحجوزات. المستخدمون: الموظفون") == "منسق"
    assert ar.role("نص بلا أدوار") == "مستخدم"
    assert ar.keywords("يحجز الموظف قاعة. يحجز الموظفون قاعة التدريب")[0] == "قاعة"
    assert localize_markdown("As موظف, I want حجز.", "ar") == "بصفتي موظف، أريد حجز."
    assert localize_markdown("## Summary", "en") == "## Summary"


def test_impact_and_deliverable_options_in_arabic(client):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Options", "language": "ar"}).json()
        client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "حجز قاعة", "description": "يحجز الموظف قاعة تدريب"})
        wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze").json()["id"])
    finally:
        set_provider_override(None)
    impact = client.get(f"{API}/projects/{project['id']}/requirements/R-1/impact", params={"lang": "ar"}).json()
    assert impact["agents"][0]["effect"].startswith("يحدد ما سيُبنى")
    options = {o["type"]: o for o in client.get(
        f"{API}/projects/{project['id']}/requirements/R-1/deliverables/options", params={"lang": "ar"}).json()["options"]}
    assert options["openapi"]["title"] == "مواصفة OpenAPI مع صفحة Swagger" and options["openapi"]["reason"] == "3 نقطة API في التصميم"
    assert options["figma"]["reason"].startswith("واجهة Figma البرمجية")
    english = client.get(f"{API}/projects/{project['id']}/requirements/R-1/deliverables/options").json()["options"]
    assert english[0]["reason"] == "3 API endpoint(s) in the design"
