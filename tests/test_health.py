def test_health_is_public(anon_client):
    response = anon_client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_agent_registry(client):
    response = client.get("/api/v1/agents")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 20  # + Tester (phase 6), UX Reviewer (phase 3), Experience Designer
    assert data["analysis_pipeline"] == ["product_owner", "business_analyst", "ux_designer",
                                         "solution_architect", "qa_tester", "scrum_master"]
    assert data["execution_enabled"] is True and data["execution_backend"] == "process"
    assert data["quality_agents"] == ["code_reviewer", "security_reviewer", "ux_reviewer", "tester"]


def test_ui_page_addresses_open_the_app(client):
    """Every page of the UI has its own address; opening one (a saved link, a reload) serves the app."""
    for path in ("/ui/", "/ui/approvals?status=approved", "/ui/projects/abc/backlog?item=T-7&item_tab=attachments"):
        res = client.get(path)
        assert res.status_code == 200 and "/ui/app.js" in res.text
    assert client.get("/ui/missing.js").status_code == 404  # files that do not exist are still not found
