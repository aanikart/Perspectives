"""Check the Claude API key works: `python -m scripts.check_api`.

Loads ANTHROPIC_API_KEY from .env (via pipeline.config), sends one short message to the cheap
model, and prints the reply and token usage. Never prints the key.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import anthropic  # noqa: E402

from pipeline import config  # noqa: E402  (loads .env)


def main() -> None:
    key = getattr(config, "ANTHROPIC_API_KEY", None)
    if not key:
        sys.exit("ANTHROPIC_API_KEY is missing from .env")
    client = anthropic.Anthropic(api_key=key)
    try:
        response = client.messages.create(
            model=config.MODEL_CHEAP,  # claude-haiku-5-5
            max_tokens=256,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": "Reply with one short sentence: is the API working?"}],
        )
    except anthropic.AuthenticationError:
        sys.exit("Authentication failed: check ANTHROPIC_API_KEY in .env")
    except anthropic.NotFoundError:
        sys.exit(f"Model not found: {config.MODEL_CHEAP}")
    except anthropic.RateLimitError:
        sys.exit("Rate limited; try again in a minute")
    except anthropic.APIStatusError as e:
        sys.exit(f"API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        sys.exit("Network error: could not reach the API")

    if response.stop_reason == "refusal":
        sys.exit("The model declined the test message")
    reply = "".join(b.text for b in response.content if b.type == "text")
    u = response.usage
    print(f"model:  {response.model}")
    print(f"reply:  {reply.strip()}")
    print(f"tokens: {u.input_tokens} input, {u.output_tokens} output")
    print(f"stop:   {response.stop_reason}")


if __name__ == "__main__":
    main()
