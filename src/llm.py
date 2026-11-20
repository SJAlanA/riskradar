"""The only gateway to Claude (contract section 1). No other module imports ``anthropic``.

``invoke`` renders a versioned prompt file, applies the per-purpose limits from ``config.json`` and
returns ``(output, usage)``. ``output`` is ``None`` whenever the caller must use its deterministic rules
fallback: offline, AI switched off, a cache miss in replay mode, an API error, a refusal, hitting
``max_tokens`` or output that fails the schema. An LLM failure never crashes a day.

Binding rules enforced here: never send ``temperature``/``top_p``/``top_k`` or ``thinking``, never force
``tool_choice``, never prefill; effort goes in ``output_config``; check ``stop_reason`` first.

Record/replay (``RISKRADAR_LLM_CACHE=off|record|replay``): one JSON file per call in ``data/llm_cache/``
keyed by a sha256 of everything that shapes the request, so graders without a key can replay an online
run exactly. ``replay`` never touches the network.
"""

import hashlib
import json
import logging
import os
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

import anthropic
from pydantic import BaseModel, ValidationError

from src.provenance import load_config
from src.security import UNTRUSTED_PREAMBLE, get_secret, redact_secrets

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
PROMPTS_DIR = ROOT / "src" / "prompts"
CACHE_DIR = ROOT / "data" / "llm_cache"
DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_FAST_MODEL = "claude-haiku-5-5"
CACHE_MODES = ("off", "record", "replay")

_PROMPT_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_HEADER = re.compile(r"^([a-z_]+):\s*(.*)$")
_API_ERRORS = (
    anthropic.APITimeoutError,
    anthropic.APIConnectionError,
    anthropic.RateLimitError,
    anthropic.APIStatusError,
)


class _Prompt(NamedTuple):
    version: str
    untrusted: bool
    system: str
    user: str


# --------------------------------------------------------------------------- prompts


def load_prompt(name: str) -> tuple[str, str]:
    """``(text, version)`` of ``src/prompts/<name>.md``. Raises ``ValueError`` for an unknown prompt."""
    if not _PROMPT_NAME.match(name):
        raise ValueError(f"invalid prompt name {name!r}")
    path = PROMPTS_DIR / f"{name}.md"
    if not path.is_file():
        raise ValueError(f"unknown prompt {name!r}: {path} does not exist")
    text = path.read_text(encoding="utf-8")
    return text, _parse(name, text).version


def _parse(name: str, text: str) -> _Prompt:
    """Header lines (``version: v1``, ``purpose: ...``, optional ``untrusted: yes``), then ``## system`` / ``## user``."""
    header, sections, current = {}, {}, None
    for line in text.splitlines():
        if line.strip() in ("## system", "## user"):
            current = line.strip()[3:]
            sections[current] = []
        elif current:
            sections[current].append(line)
        elif m := _HEADER.match(line.strip()):
            header[m.group(1)] = m.group(2).strip()
    missing = [k for k in ("version", "purpose") if k not in header] + [
        s for s in ("system", "user") if s not in sections
    ]
    if missing:
        raise ValueError(f"prompt {name!r} is missing {missing}")
    return _Prompt(
        header["version"],
        header.get("untrusted", "no").lower() in ("yes", "true"),
        "\n".join(sections["system"]).strip(),
        "\n".join(sections["user"]).strip(),
    )


def _render(template: str, variables: dict) -> str:
    """Replace ``{name}`` placeholders; other braces (JSON examples) are left alone. Missing names raise."""

    def sub(m: re.Match) -> str:
        if m.group(1) not in variables:
            raise KeyError(f"prompt placeholder {{{m.group(1)}}} has no value")
        return str(variables[m.group(1)])

    return _PLACEHOLDER.sub(sub, template)


def estimate_tokens(text: str) -> int:
    """Rough token count (4 characters per token), used offline and for both token-curve arms."""
    return len(text) // 4


# --------------------------------------------------------------------------- settings


def is_offline() -> bool:
    """True when there is no API key or ``RISKRADAR_OFFLINE=1``."""
    return os.environ.get("RISKRADAR_OFFLINE") == "1" or not get_secret("ANTHROPIC_API_KEY")


def _cache_mode() -> str:
    mode = os.environ.get("RISKRADAR_LLM_CACHE", "off") or "off"
    if mode not in CACHE_MODES:
        raise ValueError(f"RISKRADAR_LLM_CACHE must be one of {CACHE_MODES}, got {mode!r}")
    return mode


def _limits(prompt_name: str, effort: str | None, max_tokens: int | None) -> tuple[str, int, float]:
    """``(effort, max_tokens, timeout_s)`` for the prompt's purpose; explicit arguments win."""
    llm = load_config()["llm"]
    purpose = llm["purpose_by_prompt"].get(prompt_name)
    if purpose is None:
        raise ValueError(f"prompt {prompt_name!r} has no purpose in config llm.purpose_by_prompt")
    return (
        effort or llm["effort"][purpose],
        int(max_tokens or llm["max_tokens"][purpose]),
        float(llm["timeout_s"][purpose]),
    )


def _cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    price = load_config()["llm_prices_per_mtok"].get(model)
    if not price:
        return None
    return round((input_tokens * price["input"] + output_tokens * price["output"]) / 1_000_000, 6)


@lru_cache(maxsize=1)
def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=get_secret("ANTHROPIC_API_KEY"), max_retries=load_config()["llm"]["max_retries"])


# --------------------------------------------------------------------------- cache


def _cache_key(
    model: str,
    prompt_name: str,
    version: str,
    schema: type[BaseModel] | None,
    effort: str,
    max_tokens: int,
    system: str,
    user: str,
) -> str:
    material = {
        "model": model,
        "prompt": prompt_name,
        "version": version,
        "schema": schema.__name__ if schema else None,
        "effort": effort,
        "max_tokens": max_tokens,
        "system": system,
        "user": user,
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


def _cache_read(key: str) -> dict | None:
    path = CACHE_DIR / f"{key}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _cache_write(key: str, entry: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (CACHE_DIR / f"{key}.json").write_text(json.dumps(entry, indent=1, sort_keys=True), encoding="utf-8")


# --------------------------------------------------------------------------- invoke


def invoke(
    prompt_name: str,
    variables: dict,
    *,
    agent: str,
    as_of: str,
    schema: type[BaseModel] | None = None,
    fast: bool = False,
    effort: str | None = None,
    max_tokens: int | None = None,
) -> tuple[Any, dict]:
    """Call Claude with ``src/prompts/<prompt_name>.md`` rendered with ``variables``.

    Returns ``(parsed_output | text | None, usage)``; ``None`` means "use your rules fallback".
    ``usage`` always has ``input_tokens, output_tokens, estimated, latency_ms, model, prompt_version,
    cost_usd, cache, fallback_reason`` (plus ``agent``, ``as_of``, ``prompt_name``).
    """
    text, version = load_prompt(prompt_name)
    prompt = _parse(prompt_name, text)
    effort, max_tokens, timeout = _limits(prompt_name, effort, max_tokens)
    system = _render(prompt.system, variables)
    if prompt.untrusted:
        system = f"{UNTRUSTED_PREAMBLE}\n\n{system}"
    user = _render(prompt.user, variables)
    model = (
        (os.environ.get("RISKRADAR_FAST_MODEL") or DEFAULT_FAST_MODEL)
        if fast
        else (os.environ.get("RISKRADAR_MODEL") or DEFAULT_MODEL)
    )
    mode = _cache_mode()
    key = _cache_key(model, prompt_name, version, schema, effort, max_tokens, system, user)
    started = time.monotonic()

    def usage(input_tokens: int, output_tokens: int, estimated: bool, cache: str, reason: str | None) -> dict:
        return {
            "agent": agent,
            "as_of": as_of,
            "prompt_name": prompt_name,
            "model": model,
            "prompt_version": version,
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "estimated": estimated,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "cost_usd": 0.0 if estimated else _cost(model, input_tokens, output_tokens),
            "cache": cache,
            "fallback_reason": reason,
        }

    def fallback(reason: str, cache: str) -> tuple[None, dict]:
        log.info("llm fallback agent=%s prompt=%s@%s reason=%s", agent, prompt_name, version, reason)
        return None, usage(estimate_tokens(system + user), 0, True, cache, reason)

    if os.environ.get("RISKRADAR_AI", "on") == "off":
        return fallback("ai_off", "off")
    if mode != "off" and (hit := _cache_read(key)) is not None:
        output = schema.model_validate(hit["output"]) if schema else hit["output"]
        return output, usage(hit["input_tokens"], hit["output_tokens"], False, "hit", None)
    if mode == "replay":
        return fallback("cache_miss", "miss")
    if is_offline():
        return fallback("offline", "off")

    cache_state = "miss" if mode == "record" else "off"
    request = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "output_config": {"effort": effort},
    }
    log.debug("llm request %s", redact_secrets(json.dumps(request)))
    try:
        client = _client().with_options(timeout=timeout)
        response = (
            client.messages.parse(**request, output_format=schema) if schema else client.messages.create(**request)
        )
    except _API_ERRORS as exc:
        return fallback(f"api_error:{type(exc).__name__}", cache_state)
    except ValidationError:
        return fallback("schema_invalid", cache_state)

    tokens = (response.usage.input_tokens, response.usage.output_tokens)
    if response.stop_reason in ("refusal", "max_tokens"):
        log.info("llm fallback agent=%s prompt=%s@%s reason=%s", agent, prompt_name, version, response.stop_reason)
        return None, usage(*tokens, False, cache_state, response.stop_reason)
    if schema:
        output = response.parsed_output
        if output is None:
            return None, usage(*tokens, False, cache_state, "schema_invalid")
        stored = output.model_dump(mode="json")
    else:
        output = stored = "".join(b.text for b in response.content if b.type == "text")
    if mode == "record":
        _cache_write(
            key,
            {
                "prompt": prompt_name,
                "prompt_version": version,
                "model": model,
                "output": stored,
                "input_tokens": tokens[0],
                "output_tokens": tokens[1],
            },
        )
    return output, usage(*tokens, False, cache_state, None)
