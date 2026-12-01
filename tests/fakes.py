"""Fake Anthropic clients for unit tests: no network, no API key."""
import json
import re
from types import SimpleNamespace


def reply(text):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=1000, output_tokens=100))


class FakeClient:
    """Answers each request with `answer(prompt, n)` (n = 0-based call number); records prompts."""

    def __init__(self, answer):
        self.answer, self.requests = answer, []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return reply(self.answer(kwargs["messages"][0]["content"], len(self.requests) - 1))

    @property
    def prompts(self):
        return [r["messages"][0]["content"] for r in self.requests]


def n_claims_in(prompt):
    return len(re.findall(r"^Claim \d+:", prompt, flags=re.M))


def judge_with(*verdict_per_call):
    """Judge that gives every claim verdict_per_call[n] on call n (last repeats). None -> bad JSON."""
    def answer(prompt, n):
        v = verdict_per_call[min(n, len(verdict_per_call) - 1)]
        if v is None:
            return "not json"
        return json.dumps({"claims": [{"index": i, "verdict": v, "reason": f"reason {i}"}
                                      for i in range(1, n_claims_in(prompt) + 1)]})
    return FakeClient(answer)


def no_calls(prompt, n):
    raise AssertionError("LLM must not be called")
