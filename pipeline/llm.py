"""The ONE place any LLM call happens.

call_json(): load prompts/<name>.md, fill in variables, ask Claude, parse the JSON answer and
validate it with a Pydantic schema. Invalid JSON is retried once; after that, or on a refusal or
API error, we log and return None so the pipeline skips that item instead of crashing.

Every call's token usage is added to a Usage object for the run, which is saved to the
`llm_usage` table and printed as a one-line summary with an estimated cost.
"""
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

import anthropic
from pydantic import BaseModel, ValidationError

from pipeline import config, db

log = logging.getLogger("pipeline.llm")
PROMPTS_DIR = config.ROOT / "prompts"


@dataclass
class Usage:
    """Token counts for one pipeline run, per (step, model)."""
    # (step, model) -> {"calls": int, "input_tokens": int, "output_tokens": int}
    counts: dict = field(default_factory=dict)

    def add(self, step: str, model: str, input_tokens: int, output_tokens: int) -> None:
        c = self.counts.setdefault((step, model), {"calls": 0, "input_tokens": 0, "output_tokens": 0})
        c["calls"] += 1
        c["input_tokens"] += input_tokens
        c["output_tokens"] += output_tokens

    @staticmethod
    def cost(model: str, input_tokens: int, output_tokens: int) -> float:
        price_in, price_out = config.PRICES_PER_MTOK[model]
        return (input_tokens * price_in + output_tokens * price_out) / 1_000_000

    def rows(self, run_id: str) -> list[dict]:
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        return [{"run_id": run_id, "timestamp": now, "step": step, "model": model, **c,
                 "est_cost_usd": self.cost(model, c["input_tokens"], c["output_tokens"])}
                for (step, model), c in self.counts.items()]

    def total_cost(self) -> float:
        return sum(r["est_cost_usd"] for r in self.rows(""))

    def over_budget(self, budget: float | None) -> bool:
        """True if one more text (write + judge + one regeneration, BUDGET_ITEM_RESERVE_USD)
        could push this run's estimated cost past `budget`. None = no budget."""
        return budget is not None and self.total_cost() + config.BUDGET_ITEM_RESERVE_USD > budget

    def summary(self) -> str:
        calls = sum(c["calls"] for c in self.counts.values())
        tin = sum(c["input_tokens"] for c in self.counts.values())
        tout = sum(c["output_tokens"] for c in self.counts.values())
        return (f"LLM usage: {calls} calls, {tin} input + {tout} output tokens, "
                f"est. ${self.total_cost():.4f}")

    def save(self, run_id: str, db_path=None) -> None:
        if self.counts:
            db.save_llm_usage(self.rows(run_id), db_path)


def load_prompt(prompt_name: str, variables: dict) -> str:
    """Read prompts/<name>.md and replace each {key} with its value.
    (Plain replace, not str.format, so JSON braces in the prompt stay as they are.)"""
    text = (PROMPTS_DIR / f"{prompt_name}.md").read_text(encoding="utf-8")
    for key, value in variables.items():
        text = text.replace("{" + key + "}", str(value))
    return text


def parse_json(text: str, schema: type[BaseModel]) -> BaseModel | None:
    """Take the outermost {...} in the reply (tolerates ```json fences) and validate it."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        return schema.model_validate(json.loads(text[start:end + 1]))
    except (json.JSONDecodeError, ValidationError):
        return None


_client = None


def default_client():
    """One real Anthropic client per process (only created when a call is actually made)."""
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY,
                                      timeout=config.LLM_TIMEOUT_SECONDS,
                                      max_retries=config.LLM_MAX_RETRIES)
    return _client


def call_json(prompt_name: str, variables: dict, schema: type[BaseModel], model: str,
              run_usage: Usage, client=None, max_tokens: int = config.LLM_MAX_TOKENS,
              effort: str = config.LLM_EFFORT) -> BaseModel | None:
    """Ask `model` with prompts/<prompt_name>.md and return the validated answer, or None.
    `effort` is "low" for cheap checks; writing steps (framing) pass a higher one."""
    if client is None:
        if not config.ANTHROPIC_API_KEY:
            log.error("%s: ANTHROPIC_API_KEY is not set; skipping", prompt_name)
            return None
        client = default_client()
    prompt = load_prompt(prompt_name, variables)

    for attempt in (1, 2):  # first try + one retry on invalid JSON
        try:
            response = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                output_config={"effort": effort},
                messages=[{"role": "user", "content": prompt}],
            )
        # Most specific first. Log only the error type and status, never the request or key.
        except anthropic.AuthenticationError:
            log.error("%s: authentication failed (check ANTHROPIC_API_KEY); skipping", prompt_name)
            return None
        except anthropic.RateLimitError:
            log.error("%s: rate limited; skipping", prompt_name)
            return None
        except anthropic.APIStatusError as exc:
            log.error("%s: API error status %s; skipping", prompt_name, exc.status_code)
            return None
        except anthropic.APIConnectionError:
            log.error("%s: could not connect to the API; skipping", prompt_name)
            return None

        run_usage.add(prompt_name, model, response.usage.input_tokens, response.usage.output_tokens)
        if response.stop_reason == "refusal":
            log.warning("%s: model refused; skipping", prompt_name)
            return None
        text = "".join(b.text for b in response.content if b.type == "text")
        result = parse_json(text, schema)
        if result is not None:
            return result
        log.warning("%s: invalid JSON on attempt %d", prompt_name, attempt)

    log.error("%s: invalid JSON after retry; skipping", prompt_name)
    return None
