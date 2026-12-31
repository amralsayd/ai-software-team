from fastapi import APIRouter

from app.agents.specs import PIPELINE
from app.core.config import settings

router = APIRouter()
AGENT_ROLES = [
    {"key": "idea_analyst", "display_name": "Idea Analyst", "role_group": "inception"},
    {"key": "market_researcher", "display_name": "Market Researcher", "role_group": "inception"},
    {"key": "product_strategist", "display_name": "Product Strategist", "role_group": "inception"},
    {"key": "experience_designer", "display_name": "Experience Designer", "role_group": "inception"},
    {"key": "product_owner", "display_name": "Product Owner", "role_group": "product"},
    {"key": "business_analyst", "display_name": "Business Analyst", "role_group": "product"},
    {"key": "ux_designer", "display_name": "UX Designer", "role_group": "product"},
    {"key": "solution_architect", "display_name": "Solution Architect", "role_group": "architecture"},
    {"key": "scrum_master", "display_name": "Scrum Master", "role_group": "management"},
    {"key": "backend_developer", "display_name": "Backend Developer", "role_group": "development"},
    {"key": "frontend_developer", "display_name": "Frontend Developer", "role_group": "development"},
    {"key": "qa_tester", "display_name": "QA Tester", "role_group": "quality"},
    {"key": "code_reviewer", "display_name": "Code Reviewer", "role_group": "quality"},
    {"key": "security_reviewer", "display_name": "Security Reviewer", "role_group": "quality"},
    {"key": "tester", "display_name": "Tester", "role_group": "quality"},
    {"key": "ux_reviewer", "display_name": "UX Reviewer", "role_group": "quality"},
    {"key": "devops_engineer", "display_name": "DevOps Engineer", "role_group": "delivery"},
    {"key": "api_designer", "display_name": "API Designer", "role_group": "deliverables"},
    {"key": "technical_writer", "display_name": "Technical Writer", "role_group": "deliverables"},
    {"key": "ui_prototyper", "display_name": "UI Prototyper", "role_group": "deliverables"},
]

@router.get("")
def list_agent_roles():
    analysis_agents = [spec.key for spec in PIPELINE]
    return {"items": [{**role, "in_analysis_pipeline": role["key"] in analysis_agents} for role in AGENT_ROLES],
            "count": len(AGENT_ROLES), "analysis_pipeline": analysis_agents,
            "development_agents": ["backend_developer", "frontend_developer"],
            "quality_agents": ["code_reviewer", "security_reviewer", "ux_reviewer", "tester"],
            "execution_enabled": True, "execution_backend": settings.execution_backend}
