"""Realistic agent outputs for 'resume an exam after a lost connection', used with FakeProvider."""
import copy

from app.agents import schemas

PRODUCT_OWNER = {
    "summary": "Learners who lose their connection during an exam can return to the last answered question "
               "with their answers and remaining time preserved.",
    "goals": ["Reduce abandoned exams caused by connectivity loss", "Keep exam timing fair"],
    "features": [{
        "ref": "F1", "title": "Resume interrupted exam", "description": "Save progress continuously and resume it.",
        "business_value": "Fewer support tickets and retakes", "priority": "must",
        "stories": [
            {"ref": "S1", "title": "Autosave answers", "as_a": "learner", "i_want": "each answer saved as I go",
             "so_that": "I never lose work when my connection drops", "priority": "must",
             "acceptance_criteria": ["Given I answer a question, when I move on, then the answer is saved within 2 seconds"]},
            {"ref": "S2", "title": "Resume from last question", "as_a": "learner",
             "i_want": "to continue my exam attempt from the last answered question",
             "so_that": "I can finish the exam after reconnecting", "priority": "must",
             "acceptance_criteria": ["Given an unfinished exam attempt, when I reopen the exam, then I land on the next unanswered question"]},
        ],
    }],
    "concepts": [{"name": "Exam attempt", "definition": "One learner's sitting of an exam, from start to submission"},
                 {"name": "Learner", "definition": "A person taking courses and exams"}],
    "open_questions": ["Does the exam timer keep running while the learner is disconnected?"],
}

BUSINESS_ANALYST = {
    "business_rules": [{"ref": "BR1", "story_refs": ["S2"], "rule": "A submitted or expired exam attempt cannot be resumed"}],
    "edge_cases": [{"story_ref": "S2", "scenario": "Learner reopens the exam on a second device",
                    "expected_behavior": "The attempt resumes on the new device and the old session is closed"}],
    "gaps": [{"description": "Timer behaviour during disconnection is undefined",
              "question_for_owner": "Should time spent offline count against the exam time limit?"}],
    "additional_acceptance_criteria": [{"story_ref": "S1", "criterion": "Unsaved answers are retried automatically when the connection returns"}],
    "related_requirements": [{"requirement_key": "R-1", "relation": "depends_on",
                              "rationale": "Resuming needs the exam-taking flow defined in R-1"}],
    "concepts": [{"name": "Exam timer", "definition": "Countdown of the time left in an exam attempt"}],
}

UX_DESIGNER = {
    "personas": [{"name": "Mobile learner", "needs": ["Unstable connection", "Clear status of saved answers"]}],
    "design_principles": ["Never make the learner wonder whether an answer was saved"],
    "story_specs": [
        {"story_ref": "S1", "user_flow": ["Learner selects an answer", "Save indicator shows 'Saving…' then 'Saved'"],
         "screens": [{"name": "Question screen", "purpose": "Answer one question", "key_elements": ["Answer options", "Save status"]}],
         "states": [{"state": "offline", "behavior": "Banner says answers will sync when back online"},
                    {"state": "success", "behavior": "Inline 'Saved' status next to the question number"}],
         "accessibility": ["Save status changes are announced with aria-live=polite"],
         "microcopy": [{"element": "Offline banner", "text": "You're offline. Your answers will be saved when you reconnect."}],
         "ux_acceptance_criteria": ["The save status is visible without scrolling on a 360px-wide screen"],
         "usability_risks": ["Learners may refresh the page while offline"]},
        {"story_ref": "S2", "user_flow": ["Learner opens the exam", "Resume dialog shows progress", "Learner continues"],
         "screens": [{"name": "Resume dialog", "purpose": "Confirm resuming", "key_elements": ["Progress", "Time left", "Continue button"]}],
         "states": [{"state": "loading", "behavior": "Skeleton of the question screen while progress loads"},
                    {"state": "error", "behavior": "Message explains the attempt can no longer be resumed"}],
         "accessibility": ["Dialog traps focus and returns it to the first unanswered question"],
         "microcopy": [{"element": "Continue button", "text": "Continue exam"}],
         "ux_acceptance_criteria": ["The resume dialog shows answered count and time left before continuing"],
         "usability_risks": ["Learner may not notice the timer kept running"]},
    ],
}

SOLUTION_ARCHITECT = {
    "components": [{"name": "Attempt service", "kind": "backend", "responsibility": "Stores answers and attempt state"},
                   {"name": "Exam player", "kind": "frontend", "responsibility": "Renders questions and save status"}],
    "api_endpoints": [
        {"method": "PUT", "path": "/attempts/{id}/answers/{questionId}", "purpose": "Save one answer", "story_refs": ["S1"]},
        {"method": "GET", "path": "/attempts/{id}/progress", "purpose": "Load progress to resume", "story_refs": ["S2"]}],
    "data_entities": [{"name": "ExamAttempt", "fields": ["id", "learner_id", "status", "last_question_id", "time_left"],
                       "story_refs": ["S1", "S2"]}],
    "technical_risks": [{"risk": "Concurrent saves from two devices", "mitigation": "Optimistic locking on the attempt"}],
    "decisions": [{"decision": "Save each answer individually", "rationale": "Minimises lost work"}],
}

QA_TESTER = {
    "test_scenarios": [
        {"story_ref": "S1", "title": "Answer saved after moving on", "type": "functional",
         "steps": ["Start an exam", "Answer question 1", "Go to question 2"], "expected_result": "Question 1 shows 'Saved'"},
        {"story_ref": "S1", "title": "Offline banner is announced", "type": "accessibility",
         "steps": ["Go offline with a screen reader on"], "expected_result": "The offline message is announced"},
        {"story_ref": "S2", "title": "Resume after reconnect", "type": "functional",
         "steps": ["Answer 3 questions", "Close the browser", "Reopen the exam"],
         "expected_result": "Resume dialog shows 3 answered and opens question 4"},
        {"story_ref": "S2", "title": "Expired attempt cannot resume", "type": "negative",
         "steps": ["Let the attempt expire", "Reopen the exam"], "expected_result": "Error state explains why"},
    ],
    "coverage_notes": ["Timer behaviour offline cannot be tested until the open question is answered"],
}

SCRUM_MASTER = {
    "tasks": [
        {"ref": "T1", "story_ref": "S1", "title": "Answer autosave API", "type": "backend",
         "description": "Implement PUT /attempts/{id}/answers/{questionId}", "acceptance_criteria": ["Answer persisted"],
         "estimate_points": 3, "depends_on": []},
        {"ref": "T2", "story_ref": "S1", "title": "Save status indicator", "type": "frontend",
         "description": "Show saving/saved/offline states", "acceptance_criteria": ["Matches the UX states"],
         "estimate_points": 3, "depends_on": ["T1"]},
        {"ref": "T3", "story_ref": "S1", "title": "Autosave tests", "type": "testing",
         "description": "Automate S1 scenarios", "acceptance_criteria": ["Scenarios pass in CI"],
         "estimate_points": 2, "depends_on": ["T1", "T2"]},
        {"ref": "T4", "story_ref": "S2", "title": "Progress API", "type": "backend",
         "description": "Implement GET /attempts/{id}/progress for an exam attempt", "acceptance_criteria": ["Expired attempts return 409"],
         "estimate_points": 3, "depends_on": []},
        {"ref": "T5", "story_ref": "S2", "title": "Resume dialog", "type": "frontend",
         "description": "Build the resume dialog", "acceptance_criteria": ["Focus handling per UX spec"],
         "estimate_points": 5, "depends_on": ["T4"]},
        {"ref": "T6", "story_ref": "S2", "title": "Resume tests", "type": "testing",
         "description": "Automate S2 scenarios", "acceptance_criteria": ["Scenarios pass in CI"],
         "estimate_points": 2, "depends_on": ["T5"]},
    ],
    "sprint_goal_suggestion": "Learners never lose exam progress to a dropped connection",
    "delivery_risks": ["Open question on timer behaviour may change T4"],
}

OUTPUTS = {
    schemas.ProductOwnerOutput: PRODUCT_OWNER,
    schemas.BusinessAnalystOutput: BUSINESS_ANALYST,
    schemas.UxDesignerOutput: UX_DESIGNER,
    schemas.SolutionArchitectOutput: SOLUTION_ARCHITECT,
    schemas.QaOutput: QA_TESTER,
    schemas.ScrumMasterOutput: SCRUM_MASTER,
}


def responses(**overrides) -> dict:
    """Fresh copy of all outputs; override an output type with a dict, list, callable or exception."""
    result = {k: copy.deepcopy(v) for k, v in OUTPUTS.items()}
    result.update({schemas.__dict__[name]: value for name, value in overrides.items()})
    return result


# --- deliverable agents ---------------------------------------------------------------

OPENAPI_YAML = """openapi: 3.1.0
info:
  title: Exam attempts API
  version: 1.0.0
servers:
  - url: https://api.example.test
security:
  - bearerAuth: []
paths:
  /attempts/{id}/answers/{questionId}:
    put:
      operationId: saveAnswer
      summary: Save one answer
      tags: [Resume interrupted exam]
      x-stories: [S-1]
      parameters:
        - {name: id, in: path, required: true, schema: {type: string, format: uuid, example: 3fa85f64-5717-4562-b3fc-2c963f66afa6}}
        - {name: questionId, in: path, required: true, schema: {type: string, example: q-12}}
      requestBody:
        required: true
        content:
          application/json:
            schema: {$ref: '#/components/schemas/Answer'}
      responses:
        '204': {description: Saved}
        '409': {description: Attempt is submitted or expired}
  /attempts/{id}/progress:
    get:
      operationId: getProgress
      summary: Load progress to resume
      tags: [Resume interrupted exam]
      x-stories: [S-2]
      parameters:
        - {name: id, in: path, required: true, schema: {type: string, format: uuid}}
      responses:
        '200':
          description: Progress
          content:
            application/json:
              schema: {$ref: '#/components/schemas/Progress'}
components:
  securitySchemes:
    bearerAuth: {type: http, scheme: bearer}
  schemas:
    Answer:
      type: object
      required: [optionIds]
      properties:
        optionIds: {type: array, items: {type: string, example: opt-b}}
    Progress:
      type: object
      properties:
        answered: {type: integer, example: 3}
        nextQuestionId: {type: string, example: q-4}
        timeLeftSeconds: {type: integer, example: 840}
"""

API_DESIGNER = {"openapi_yaml": OPENAPI_YAML, "assumptions": ["Answers are saved with PUT so retries are idempotent"]}

TECHNICAL_WRITER = {"markdown": "# Integration guide\n\n## Overview\nResume exams.\n\n## Authentication\nBearer token.\n\n"
                                "## Endpoints\n- `PUT /attempts/{id}/answers/{questionId}`\n- `GET /attempts/{id}/progress`\n\n"
                                "## Typical flows\nSave, then resume.\n\n## Error handling\n409 when expired.\n"}

UI_PROTOTYPER = {
    "files": [
        {"path": "index.html", "content": "<!doctype html><html lang=\"en\"><head><link rel=\"stylesheet\" href=\"styles.css\">"
                                          "</head><body><main><section id=\"question\"><h1>Question screen</h1></section>"
                                          "<section id=\"resume\" role=\"dialog\"><h2>Resume dialog</h2>"
                                          "<button>Continue exam</button></section></main><script src=\"app.js\"></script></body></html>"},
        {"path": "styles.css", "content": "button:focus{outline:3px solid #1d4ed8}"},
        {"path": "app.js", "content": "document.querySelector('button').addEventListener('click', () => {});"},
    ],
    "screens": ["Question screen", "Resume dialog"],
    "notes": ["State switcher is in the top bar"],
}

from app.agents import deliverable_specs  # noqa: E402

DELIVERABLE_OUTPUTS = {deliverable_specs.OpenApiOutput: API_DESIGNER,
                       deliverable_specs.IntegrationGuideOutput: TECHNICAL_WRITER,
                       deliverable_specs.PrototypeOutput: UI_PROTOTYPER}


def all_responses(**overrides) -> dict:
    """Analysis + deliverable agent outputs; override by output class name."""
    result = {k: copy.deepcopy(v) for k, v in {**OUTPUTS, **DELIVERABLE_OUTPUTS}.items()}
    by_name = {cls.__name__: cls for cls in result}
    result.update({by_name[name]: value for name, value in overrides.items()})
    return result
