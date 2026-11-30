"""llm.call_json tests with a fake client: no network, no API key needed."""
import logging
import sqlite3
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from pipeline import config, db, llm
from pipeline.cluster import SameEvent

VARS = {"outlet_a": "BBC News", "title_a": "Senate passes rail bill", "abstract_a": "Vote 71-27.",
        "outlet_b": "Fox News", "title_b": "Rail bill clears Senate", "abstract_b": "Heads to House."}
SECRET = "sk-ant-test-SECRET-should-never-be-logged"


def reply(text, stop_reason="end_turn", tin=100, tout=20):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking="..."), SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason, usage=SimpleNamespace(input_tokens=tin, output_tokens=tout))


class FakeClient:
    """Returns the queued replies (or raises queued exceptions) in order; records requests."""

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def call(client, usage=None):
    return llm.call_json("cluster_check", VARS, SameEvent, config.MODEL_CHEAP,
                         usage or llm.Usage(), client=client)


def test_valid_json_parsed():
    client = FakeClient(reply('```json\n{"same_event": true, "reason": "Same vote."}\n```'))
    result = call(client)
    assert result == SameEvent(same_event=True, reason="Same vote.")
    req = client.requests[0]
    assert req["model"] == "claude-haiku-5-5"
    assert req["output_config"] == {"effort": "low"}
    assert "thinking" not in req and "tool_choice" not in req


def test_invalid_json_retried_once_then_none():
    client = FakeClient(reply("yes they are"), reply('{"same_event": "maybe"}'), reply("{}"))
    assert call(client) is None
    assert len(client.requests) == 2


def test_invalid_then_valid_succeeds():
    client = FakeClient(reply("not json"), reply('{"same_event": false, "reason": "Different."}'))
    assert call(client).same_event is False


def test_refusal_returns_none_without_retry():
    client = FakeClient(reply("", stop_reason="refusal"))
    assert call(client) is None and len(client.requests) == 1


def test_usage_accumulated_and_cost():
    usage = llm.Usage()
    client = FakeClient(reply('{"same_event": true, "reason": "x"}', tin=1000, tout=50),
                        reply("bad", tin=1000, tout=50), reply('{"same_event": false, "reason": "y"}', tin=1000, tout=50))
    call(client, usage)
    call(client, usage)
    c = usage.counts[("cluster_check", "claude-haiku-5-5")]
    assert c == {"calls": 3, "input_tokens": 3000, "output_tokens": 150}
    # haiku: $0.10 / MTok in, $0.50 / MTok out
    assert usage.total_cost() == pytest.approx(3000 * 0.10 / 1e6 + 150 * 0.50 / 1e6)
    assert "3 calls" in usage.summary()


def test_usage_written_to_db(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    usage = llm.Usage()
    usage.add("cluster_check", "claude-haiku-5-5", 2_000_000, 0)
    usage.add("framing", "claude-sonnet-5-5", 0, 100_000)
    usage.save("run1", path)
    rows = sqlite3.connect(path).execute(
        "SELECT run_id, step, model, calls, input_tokens, output_tokens, est_cost_usd "
        "FROM llm_usage ORDER BY step").fetchall()
    assert rows == [("run1", "cluster_check", "claude-haiku-5-5", 1, 2_000_000, 0, pytest.approx(0.20)),
                    ("run1", "framing", "claude-sonnet-5-5", 1, 0, 100_000, pytest.approx(1.00))]


def test_prompt_loaded_and_filled():
    client = FakeClient(reply('{"same_event": true, "reason": "x"}'))
    call(client)
    prompt = client.requests[0]["messages"][0]["content"]
    template = (config.ROOT / "prompts" / "cluster_check.md").read_text()
    assert "Article A (BBC News): Senate passes rail bill" in prompt
    assert "Heads to House." in prompt
    assert "{title_a}" in template and "{title_a}" not in prompt
    assert '{"same_event": true or false' in prompt  # JSON example braces untouched


def _errors():
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = lambda code: httpx2.Response(code, request=req)
    return [anthropic.AuthenticationError(f"bad key {SECRET}", response=resp(401), body=None),
            anthropic.RateLimitError("slow down", response=resp(429), body=None),
            anthropic.InternalServerError("oops", response=resp(500), body=None),
            anthropic.APIConnectionError(request=req)]


@pytest.mark.parametrize("error", _errors(), ids=lambda e: type(e).__name__)
def test_api_errors_return_none_and_never_log_key(monkeypatch, caplog, error):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", SECRET)
    with caplog.at_level(logging.DEBUG):
        assert call(FakeClient(error)) is None
        call(FakeClient(reply("junk"), reply("junk")))
    assert caplog.records  # something was logged
    assert SECRET not in caplog.text


def test_missing_key_skips_without_client(monkeypatch, caplog):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    assert llm.call_json("cluster_check", VARS, SameEvent, config.MODEL_CHEAP, llm.Usage()) is None
    assert "not set" in caplog.text


def test_client_has_short_timeout(monkeypatch):
    """A hung request must not stall a run: the client gets a short timeout (no network here)."""
    seen = {}

    class FakeAnthropic:
        def __init__(self, **kw):
            seen.update(kw)

    monkeypatch.setattr(llm, "_client", None)
    monkeypatch.setattr(llm.anthropic, "Anthropic", FakeAnthropic)
    llm.default_client()
    assert seen["timeout"] == llm.config.LLM_TIMEOUT_SECONDS == 60
    assert seen["max_retries"] == 2


def test_timeout_returns_none(monkeypatch, caplog):
    import httpx2

    class Hangs:
        class messages:
            @staticmethod
            def create(**kw):
                raise llm.anthropic.APITimeoutError(httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))

    from pipeline.cluster import SameEvent
    assert llm.call_json("cluster_check", {k: "x" for k in ("outlet_a", "title_a", "abstract_a",
                         "outlet_b", "title_b", "abstract_b")}, SameEvent, "claude-haiku-5-5",
                         llm.Usage(), client=Hangs()) is None
