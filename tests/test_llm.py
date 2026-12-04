"""src/llm.py against a fake Anthropic client: limits, fallbacks, record/replay and the forbidden parameters."""

import re
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from pydantic import BaseModel

from src import llm
from src.security import UNTRUSTED_PREAMBLE

FORBIDDEN = {"temperature", "top_p", "top_k", "thinking", "tool_choice"}
PROMPTS = {
    "briefing_writer": "version: v1\npurpose: brief prose\n\n## system\nYou write briefs.\n\n## user\nFacts: {facts}\n",
    "intel_classifier": (
        "version: v2\npurpose: classify one item\nuntrusted: yes\n\n## system\nClassify the item."
        '\n\n## user\n{item}\nReply as JSON like {"category": "..."}\n'
    ),
    "qa_parse": "version: v1\npurpose: parse a question\n\n## system\nParse.\n\n## user\n{question}\n",
}


class Parsed(BaseModel):
    category: str


class FakeClient:
    """Records every request; answers with ``response`` or raises ``error``."""

    def __init__(self, response=None, error: Exception | None = None):
        self.response, self.error = response, error
        self.calls: list[dict] = []
        self.timeouts: list[float] = []
        self.messages = SimpleNamespace(parse=self._call("parse"), create=self._call("create"))

    def with_options(self, *, timeout):
        self.timeouts.append(timeout)
        return self

    def _call(self, method):
        def call(**kwargs):
            self.calls.append({"method": method, **kwargs})
            if self.error:
                raise self.error
            return self.response

        return call


def response(text="ok", parsed=None, stop_reason="end_turn"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        parsed_output=parsed,
        usage=SimpleNamespace(input_tokens=1000, output_tokens=200),
        content=[SimpleNamespace(type="text", text=text)],
    )


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    for name, text in PROMPTS.items():
        (prompts / f"{name}.md").write_text(text)
    monkeypatch.setattr(llm, "PROMPTS_DIR", prompts)
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path / "llm_cache")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    for var in ("RISKRADAR_OFFLINE", "RISKRADAR_LLM_CACHE", "RISKRADAR_AI", "RISKRADAR_MODEL", "RISKRADAR_FAST_MODEL"):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def use(env, client: FakeClient) -> FakeClient:
    env.setattr(llm, "_client", lambda: client)
    return client


def call(name="briefing_writer", **kw):
    variables = {
        "briefing_writer": {"facts": "S04 high"},
        "intel_classifier": {"item": "Port closed"},
        "qa_parse": {"question": "What if S04 is late?"},
    }[name]
    return llm.invoke(name, variables, agent="test", as_of="2026-08-03", **kw)


def test_offline_falls_back_with_estimated_usage(env):
    client = use(env, FakeClient(response()))
    env.setenv("RISKRADAR_OFFLINE", "1")
    out, usage = call()
    assert out is None and usage["fallback_reason"] == "offline" and usage["estimated"] is True
    assert usage["input_tokens"] == llm.estimate_tokens("You write briefs.Facts: S04 high")
    assert usage["cost_usd"] == 0.0 and client.calls == []
    assert set(usage) >= {
        "input_tokens",
        "output_tokens",
        "estimated",
        "latency_ms",
        "model",
        "prompt_version",
        "cost_usd",
        "cache",
        "fallback_reason",
    }


def test_no_api_key_means_offline(env):
    env.delenv("ANTHROPIC_API_KEY")
    env.setattr("src.security._dotenv", dict)  # ignore a key in a local .env
    assert llm.is_offline()


@pytest.mark.parametrize(
    "name, effort, max_tokens, timeout",
    [
        ("briefing_writer", "medium", 16000, 120.0),
        ("intel_classifier", "low", 4096, 30.0),
        ("qa_parse", "low", 4096, 30.0),
    ],
)
def test_request_uses_purpose_limits_from_config(env, name, effort, max_tokens, timeout):
    client = use(env, FakeClient(response()))
    out, usage = call(name)
    req = client.calls[0]
    assert out == "ok" and usage["fallback_reason"] is None
    assert req["max_tokens"] == max_tokens and req["output_config"] == {"effort": effort}
    assert client.timeouts == [timeout]


def test_request_never_sends_forbidden_parameters_or_prefill(env):
    client = use(env, FakeClient(response(parsed=Parsed(category="tariff"))))
    call("briefing_writer")
    call("intel_classifier", schema=Parsed, fast=True)
    for req in client.calls:
        assert not FORBIDDEN & set(req), req
        assert [m["role"] for m in req["messages"]] == ["user"]


def test_schema_uses_parse_and_reports_real_cost(env):
    client = use(env, FakeClient(response(parsed=Parsed(category="tariff"))))
    out, usage = call("intel_classifier", schema=Parsed, fast=True)
    req = client.calls[0]
    assert req["method"] == "parse" and req["output_format"] is Parsed and req["model"] == "claude-haiku-5-5"
    assert out == Parsed(category="tariff")
    assert usage["estimated"] is False and usage["cost_usd"] == pytest.approx((1000 * 0.10 + 200 * 0.50) / 1e6)


def test_untrusted_prompt_starts_with_preamble_and_keeps_literal_braces(env):
    client = use(env, FakeClient(response()))
    call("intel_classifier")
    req = client.calls[0]
    assert req["system"].startswith(UNTRUSTED_PREAMBLE)
    assert '{"category": "..."}' in req["messages"][0]["content"]


def test_unknown_prompt_raises(env):
    with pytest.raises(ValueError):
        llm.invoke("no_such_prompt", {}, agent="test", as_of="2026-08-03")
    (llm.PROMPTS_DIR / "unmapped.md").write_text(PROMPTS["qa_parse"])
    with pytest.raises(ValueError, match="purpose"):
        llm.invoke("unmapped", {"question": "x"}, agent="test", as_of="2026-08-03")


def test_missing_placeholder_raises(env):
    use(env, FakeClient(response()))
    with pytest.raises(KeyError):
        llm.invoke("briefing_writer", {}, agent="test", as_of="2026-08-03")


@pytest.mark.parametrize("schema, answer", [(None, "brief text"), (Parsed, Parsed(category="weather"))])
def test_record_then_replay_needs_no_network(env, schema, answer):
    env.setenv("RISKRADAR_LLM_CACHE", "record")
    use(env, FakeClient(response(text="brief text", parsed=answer if schema else None)))
    recorded, usage = call("intel_classifier", schema=schema)
    assert recorded == answer and usage["cache"] == "miss"

    env.setenv("RISKRADAR_LLM_CACHE", "replay")
    env.setenv("RISKRADAR_OFFLINE", "1")
    network = use(env, FakeClient(error=AssertionError("network used in replay")))
    replayed, usage = call("intel_classifier", schema=schema)
    assert replayed == answer and usage["cache"] == "hit" and usage["fallback_reason"] is None
    assert network.calls == []


def test_replay_miss_falls_back_without_network(env):
    env.setenv("RISKRADAR_LLM_CACHE", "replay")
    client = use(env, FakeClient(response()))
    out, usage = call()
    assert out is None and usage["fallback_reason"] == "cache_miss" and client.calls == []


def test_cache_key_changes_with_effort_and_max_tokens(env):
    env.setenv("RISKRADAR_LLM_CACHE", "record")
    use(env, FakeClient(response()))
    call()
    call(effort="low")
    call(max_tokens=8000)
    assert len(list(llm.CACHE_DIR.glob("*.json"))) == 3


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_bad_stop_reason_falls_back(env, stop_reason):
    use(env, FakeClient(response(stop_reason=stop_reason)))
    out, usage = call()
    assert out is None and usage["fallback_reason"] == stop_reason and usage["estimated"] is False


def test_schema_output_missing_falls_back(env):
    use(env, FakeClient(response(parsed=None)))
    out, usage = call("intel_classifier", schema=Parsed)
    assert out is None and usage["fallback_reason"] == "schema_invalid"


@pytest.mark.parametrize(
    "error",
    [
        anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com")),
        anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com")),
        anthropic.APIStatusError(
            "overloaded",
            body=None,
            response=httpx2.Response(529, request=httpx2.Request("POST", "https://api.anthropic.com")),
        ),
    ],
)
def test_api_error_falls_back(env, error):
    use(env, FakeClient(error=error))
    out, usage = call()
    assert out is None and usage["fallback_reason"] == f"api_error:{type(error).__name__}"


def test_ai_off_falls_back(env):
    client = use(env, FakeClient(response()))
    env.setenv("RISKRADAR_AI", "off")
    out, usage = call()
    assert out is None and usage["fallback_reason"] == "ai_off" and client.calls == []


def test_only_llm_module_imports_anthropic():
    src = Path(__file__).resolve().parents[1] / "src"
    importers = [
        p.relative_to(src).as_posix()
        for p in src.rglob("*.py")
        if re.search(r"^\s*(import|from)\s+anthropic\b", p.read_text(), re.MULTILINE)
    ]
    assert importers == ["llm.py"]
