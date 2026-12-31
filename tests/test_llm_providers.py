"""Provider wiring checked against a local HTTP server that records requests (no real API calls)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.agents.schemas import ConceptDraft
from app.llm.base import LLMError, LLMOutputInvalid


class Recorder:
    def __init__(self, reply: dict, status: int = 200):
        self.reply, self.status, self.requests = reply, status, []
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["content-length"]))
                recorder.requests.append({"path": self.path, "headers": dict(self.headers), "body": json.loads(body)})
                payload = json.dumps(recorder.reply).encode()
                self.send_response(recorder.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


def _claude_message(text: str, stop_reason: str = "end_turn") -> dict:
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": text}], "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 1200, "output_tokens": 80}}


def _anthropic(recorder):
    import anthropic

    from app.llm.anthropic_provider import AnthropicProvider

    client = anthropic.Anthropic(api_key="test-key", base_url=recorder.url, max_retries=0)
    return AnthropicProvider(model="claude-opus-5-5", client=client)


def test_claude_request_uses_structured_output_effort_and_fallback():
    recorder = Recorder(_claude_message(json.dumps({"name": "Exam attempt", "definition": "One sitting"})))
    try:
        result = _anthropic(recorder).generate(system="You are the Product Owner.", user="Analyse this",
                                               output_type=ConceptDraft)
    finally:
        recorder.close()
    assert result.output == ConceptDraft(name="Exam attempt", definition="One sitting")
    assert (result.provider, result.model, result.input_tokens, result.output_tokens) == (
        "anthropic", "claude-opus-5-5", 1200, 80)
    [request] = recorder.requests
    body = request["body"]
    assert request["path"].startswith("/v1/messages")
    assert body["model"] == "claude-opus-5-5"
    assert body["system"] == "You are the Product Owner."
    assert body["messages"] == [{"role": "user", "content": "Analyse this"}]
    assert body["output_config"]["effort"] == "high"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert set(body["output_config"]["format"]["schema"]["properties"]) == {"name", "definition"}
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in request["headers"]["anthropic-beta"]
    assert "thinking" not in body and "temperature" not in body


def test_claude_refusal_and_truncation_are_reported():
    for stop_reason, error, message in (("refusal", LLMError, "declined"), ("max_tokens", LLMOutputInvalid, "max_tokens")):
        recorder = Recorder(_claude_message("{}", stop_reason=stop_reason))
        try:
            with pytest.raises(error, match=message):
                _anthropic(recorder).generate(system="s", user="u", output_type=ConceptDraft)
        finally:
            recorder.close()


def test_claude_auth_error_has_a_clear_message():
    recorder = Recorder({"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}},
                        status=401)
    try:
        with pytest.raises(LLMError, match="authentication failed"):
            _anthropic(recorder).generate(system="s", user="u", output_type=ConceptDraft)
    finally:
        recorder.close()


def test_ollama_native_request_context_and_validation(monkeypatch):
    import httpx
    from app.llm import ollama_provider
    from app.llm.ollama_provider import OllamaProvider

    seen = []
    reply = {"message": {"content": json.dumps({"name": "Learner", "definition": "Takes exams"})},
             "prompt_eval_count": 300, "eval_count": 20}

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=reply)
    ollama_provider.set_transport(httpx.MockTransport(handler))
    monkeypatch.setattr(ollama_provider.settings, "llm_local_num_ctx", 8192)
    try:
        result = OllamaProvider(model="qwen3:14b", base_url="http://ollama:11434/v1").generate(
            system="sys", user="usr", output_type=ConceptDraft)
        assert result.output.name == "Learner" and result.input_tokens == 300
        body = seen[0]
        assert body["options"]["num_ctx"] == 8192 and body["stream"] is False and body["model"] == "qwen3:14b"
        assert body["format"]["type"] == "object" and "$defs" not in json.dumps(body["format"])
        reply["message"]["content"] = "not json"
        with pytest.raises(LLMOutputInvalid):
            OllamaProvider(model="qwen3:14b").generate(system="sys", user="usr", output_type=ConceptDraft)
        reply.update(prompt_eval_count=8190)  # the whole window used: the context was cut
        with pytest.raises(LLMError, match="context was cut"):
            OllamaProvider(model="qwen3:14b").generate(system="sys", user="usr", output_type=ConceptDraft)
        with pytest.raises(LLMError, match="does not fit"):  # refused before calling
            OllamaProvider(model="qwen3:14b").generate(system="sys", user="x" * 40000, output_type=ConceptDraft)
        assert len(seen) == 3
    finally:
        ollama_provider.set_transport(None)


def test_inline_schema_resolves_references():
    from app.agents.specs import PRODUCT_OWNER
    from app.llm.anthropic_provider import strict_json_schema
    from app.llm.ollama_provider import inline_schema
    schema = inline_schema(strict_json_schema(PRODUCT_OWNER.output_type))
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text
    assert schema["properties"]["features"]["items"]["properties"]["stories"]["items"]["type"] == "object"


def test_router_follows_hybrid_settings(monkeypatch):
    from app.llm import router
    from app.llm.anthropic_provider import AnthropicProvider
    from app.llm.ollama_provider import OllamaProvider

    monkeypatch.setattr(router.settings, "llm_local_model", "qwen3:14b")
    monkeypatch.setattr(router.settings, "llm_cloud_api_key", "test-key")
    monkeypatch.setattr(router.settings, "llm_cloud_provider", "anthropic")
    monkeypatch.setattr(router.settings, "llm_default_mode", "hybrid")
    monkeypatch.setattr(router.settings, "llm_local_agents", "qa_tester, scrum_master")
    assert isinstance(router.provider_for("qa_tester"), OllamaProvider)
    assert isinstance(router.provider_for("product_owner"), AnthropicProvider)
    monkeypatch.setattr(router.settings, "llm_default_mode", "local")
    assert isinstance(router.provider_for("product_owner"), OllamaProvider)
    monkeypatch.setattr(router.settings, "llm_default_mode", "cloud")
    assert isinstance(router.provider_for("qa_tester"), AnthropicProvider)
    monkeypatch.setattr(router.settings, "llm_cloud_provider", "openai")
    with pytest.raises(LLMError, match="not supported"):
        router.provider_for("product_owner")


def test_strict_schema_closes_every_object():
    from app.agents.schemas import PIPELINE_OUTPUTS
    from app.llm.anthropic_provider import strict_json_schema

    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            for value in node.values():
                yield from objects(value)
        elif isinstance(node, list):
            for value in node:
                yield from objects(value)

    for model in PIPELINE_OUTPUTS:
        schema = strict_json_schema(model)
        found = list(objects(schema))
        assert found, model
        for obj in found:
            assert obj["additionalProperties"] is False
            assert set(obj["required"]) == set(obj["properties"])
        assert "minLength" not in json.dumps(schema) and "minimum" not in json.dumps(schema)
