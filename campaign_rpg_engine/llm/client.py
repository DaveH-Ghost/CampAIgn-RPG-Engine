"""
client.py

LLM client for OpenAI-compatible providers (OpenRouter, Featherless, local).
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict
from typing import TypeVar

from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, ValidationError

from campaign_rpg_engine.llm.token_estimate import prompt_exceeds_max_input
from campaign_rpg_engine.llm.types import LLMResponse


def _load_environment() -> None:
    load_dotenv()
    load_dotenv(".env.local", override=True)


_load_environment()

PROVIDER_OPENROUTER = "openrouter"
PROVIDER_FEATHERLESS = "featherless"
PROVIDER_LOCAL = "local"
# Accepted alias for the local provider (LLM_PROVIDER=ollama behaves like local).
PROVIDER_OLLAMA_ALIAS = "ollama"

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
FEATHERLESS_BASE_URL = "https://api.featherless.ai/v1"

DEFAULT_OPENROUTER_MODEL = "deepseek/deepseek-v4-flash"
DEFAULT_FEATHERLESS_MODEL = "deepseek-ai/DeepSeek-V4-Flash"

# Local OpenAI-compatible servers (Ollama, LM Studio, llama.cpp, vLLM, ...).
DEFAULT_LOCAL_LLM_BASE_URL = "http://localhost:11434/v1"
# Ollama ignores the key, but the OpenAI SDK requires a non-empty api_key.
DEFAULT_LOCAL_LLM_API_KEY = "local"

# Opt-in schema-constrained JSON output for the local provider (``local`` only).
# LOCAL_LLM_FORCE_JSON = json_schema | schema | 1 | true | on | yes  -> JSON schema
# LOCAL_LLM_FORCE_JSON = json | json_object                          -> plain JSON mode
# unset / 0 / false / off                                            -> unchanged default
LOCAL_LLM_FORCE_JSON_ENV = "LOCAL_LLM_FORCE_JSON"
_FORCE_JSON_SCHEMA_VALUES = frozenset({"1", "true", "on", "yes", "json_schema", "schema"})
_FORCE_JSON_OBJECT_VALUES = frozenset({"json", "json_object"})
# Static (pre-locked-verbs) schema from the AgentCompoundTurn model, for A/B runs.
_FORCE_JSON_STATIC_SCHEMA_VALUES = frozenset({"json_schema_static", "static_schema", "static"})

# Back-compat alias used by older call sites / docs.
DEFAULT_MODEL = os.getenv("OPENROUTER_MODEL", DEFAULT_OPENROUTER_MODEL)

T = TypeVar("T", bound=BaseModel)


class LLMParseError(ValueError):
    """Raised when LLM output is not valid JSON or fails schema validation."""

    def __init__(self, message: str, *, raw_response: str | None = None):
        super().__init__(message)
        self.raw_response = raw_response


class PromptTooLargeError(RuntimeError):
    """Raised when the estimated prompt exceeds ``LLM_MAX_INPUT_TOKENS``."""

    def __init__(self, estimate: int, limit: int):
        self.estimate = estimate
        self.limit = limit
        super().__init__(
            f"Prompt too large: ~{estimate} estimated input tokens exceeds "
            f"limit of {limit} (LLM_MAX_INPUT_TOKENS). Shorten memory, lorebooks, "
            f"or raise the limit in settings / .env."
        )


class ConcurrencyLimitError(RuntimeError):
    """Raised when the provider rejects a call for overlapping / concurrent usage."""

    ERROR_CODE = "concurrency_limit_exceeded"

    def __init__(
        self,
        message: str | None = None,
        *,
        status_code: int | None = None,
        provider_code: str | None = None,
        raw_message: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.provider_code = provider_code
        self.raw_message = raw_message or message or ""
        super().__init__(
            message
            or (
                "LLM concurrency limit exceeded. Another request is probably still "
                "in flight (memory consolidation or affinity). Disable Concurrent "
                "LLM calls for one-at-a-time providers, then retry."
            )
        )


_CONCURRENCY_TOKEN_RE = (
    "concurrency_limit",
    "concurrency limit",
    "concurrent request",
    "concurrent unit",
    "concurrent calls",
    "concurrent llm",
    "over limit by",
    "plan concurrency",
    "concurrency cost",
)


def _error_text_blobs(exc: BaseException) -> list[str]:
    """Collect string fragments from provider exception shapes (OpenAI / Featherless)."""
    blobs: list[str] = [str(exc)]
    for attr in ("message", "code", "type", "param"):
        value = getattr(exc, attr, None)
        if value is not None:
            blobs.append(str(value))
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        blobs.append(str(body))
        err = body.get("error")
        if isinstance(err, dict):
            for key in ("message", "code", "type"):
                if err.get(key) is not None:
                    blobs.append(str(err[key]))
        elif isinstance(err, str):
            blobs.append(err)
    elif body is not None:
        blobs.append(str(body))
    response = getattr(exc, "response", None)
    if response is not None:
        text = getattr(response, "text", None)
        if text:
            blobs.append(str(text))
    return blobs


def _blob_suggests_concurrency(text: str) -> bool:
    lowered = text.lower()
    if "concurren" in lowered:
        return True
    return any(token in lowered for token in _CONCURRENCY_TOKEN_RE)


def is_concurrency_limit_error(exc: BaseException) -> bool:
    """
    True when *exc* looks like a provider concurrency / overlapping-request limit.

    Robust to Featherless/OpenRouter wording changes: combines HTTP 429 (when
    present) with concurrency-related codes or message tokens. Generic rate
    limits without concurrency signals return False.
    """
    if isinstance(exc, ConcurrencyLimitError):
        return True

    status = getattr(exc, "status_code", None)
    blobs = _error_text_blobs(exc)
    joined = "\n".join(blobs)
    has_concurrency_signal = _blob_suggests_concurrency(joined)

    provider_code = None
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("code") is not None:
            provider_code = str(err["code"])
    code_attr = getattr(exc, "code", None)
    if code_attr is not None:
        provider_code = provider_code or str(code_attr)
    if provider_code and "concurren" in provider_code.lower():
        return True

    if status == 429 and has_concurrency_signal:
        return True
    # Some SDKs omit status_code but embed 429 + concurrency in the message.
    if has_concurrency_signal and ("429" in joined or "concurrency_limit" in joined.lower()):
        return True
    return False


def concurrency_limit_error_from_exception(exc: BaseException) -> ConcurrencyLimitError:
    """Build a ``ConcurrencyLimitError`` from a provider exception."""
    status = getattr(exc, "status_code", None)
    provider_code = None
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("code") is not None:
            provider_code = str(err["code"])
    if provider_code is None and getattr(exc, "code", None) is not None:
        provider_code = str(exc.code)
    return ConcurrencyLimitError(
        status_code=int(status) if status is not None else None,
        provider_code=provider_code,
        raw_message=str(exc),
    )


def _reraise_classified_api_error(exc: BaseException) -> None:
    if is_concurrency_limit_error(exc):
        raise concurrency_limit_error_from_exception(exc) from exc
    raise exc


def get_llm_provider() -> str:
    """Return active provider id (``openrouter``, ``featherless`` or ``local``).

    ``ollama`` is accepted as an alias for ``local``. Unknown values fall back
    to ``openrouter``.
    """
    raw = (os.environ.get("LLM_PROVIDER") or PROVIDER_OPENROUTER).strip().lower()
    if raw == PROVIDER_OLLAMA_ALIAS:
        return PROVIDER_LOCAL
    if raw in (PROVIDER_OPENROUTER, PROVIDER_FEATHERLESS, PROVIDER_LOCAL):
        return raw
    return PROVIDER_OPENROUTER


def concurrent_llm_calls_enabled() -> bool:
    """
    Whether overlapping LLM calls are allowed (default True).

    When False (e.g. Featherless Premium with a 4-unit DeepSeek model):
    memory consolidations run synchronously before the turn returns, and
    affinity Call A/B run sequentially.
    """
    raw = (os.environ.get("LLM_CONCURRENT_CALLS") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def set_concurrent_llm_calls(enabled: bool) -> None:
    """Set process-wide concurrent LLM policy (Studio Settings / tests)."""
    os.environ["LLM_CONCURRENT_CALLS"] = "1" if enabled else "0"


def resolve_llm_model(explicit: str | None = None) -> str:
    """Resolve model id for the active provider (or *explicit* override)."""
    if explicit and explicit.strip():
        return explicit.strip()
    provider = get_llm_provider()
    if provider == PROVIDER_FEATHERLESS:
        return os.getenv("FEATHERLESS_MODEL", "").strip() or DEFAULT_FEATHERLESS_MODEL
    if provider == PROVIDER_LOCAL:
        model = os.getenv("LOCAL_LLM_MODEL", "").strip()
        if not model:
            raise RuntimeError(
                "LOCAL_LLM_MODEL not set (LLM_PROVIDER=local).\n\n"
                "Set it to a model your local server has, e.g. an Ollama tag "
                "from ``ollama list`` such as LOCAL_LLM_MODEL=qwen2.5:7b. "
                "You can also set it in Studio Settings (gear) for this process only."
            )
        return model
    return os.getenv("OPENROUTER_MODEL", "").strip() or DEFAULT_OPENROUTER_MODEL


def get_local_llm_base_url() -> str:
    """Base URL for the local OpenAI-compatible server (``LOCAL_LLM_BASE_URL``)."""
    return os.getenv("LOCAL_LLM_BASE_URL", "").strip() or DEFAULT_LOCAL_LLM_BASE_URL


def _provider_missing_key_message(provider: str, key_env: str, docs_url: str) -> str:
    return (
        f"{key_env} not found (LLM_PROVIDER={provider}).\n\n"
        "How to fix (simple steps):\n"
        "1. In PowerShell, run:\n"
        "   copy .env.example .env\n"
        "2. Open the new .env file and set LLM_PROVIDER plus the matching API key.\n"
        "3. (Optional) You can also create a .env.local file for your personal settings.\n"
        "4. Or use Studio Settings (gear) for this process only.\n\n"
        f"Get a key here: {docs_url}"
    )


def get_llm_client() -> OpenAI:
    """Return an OpenAI client for the configured provider."""
    provider = get_llm_provider()
    if provider == PROVIDER_LOCAL:
        api_key = (os.getenv("LOCAL_LLM_API_KEY") or "").strip() or DEFAULT_LOCAL_LLM_API_KEY
        return OpenAI(
            base_url=get_local_llm_base_url(),
            api_key=api_key,
        )

    if provider == PROVIDER_FEATHERLESS:
        api_key = (os.getenv("FEATHERLESS_API_KEY") or "").strip()
        if not api_key:
            raise RuntimeError(
                _provider_missing_key_message(
                    PROVIDER_FEATHERLESS,
                    "FEATHERLESS_API_KEY",
                    "https://featherless.ai/account/api-keys",
                )
            )
        return OpenAI(
            base_url=FEATHERLESS_BASE_URL,
            api_key=api_key,
        )

    api_key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError(
            _provider_missing_key_message(
                PROVIDER_OPENROUTER,
                "OPENROUTER_API_KEY",
                "https://openrouter.ai/",
            )
        )
    return OpenAI(
        base_url=OPENROUTER_BASE_URL,
        api_key=api_key,
    )


def local_force_json_mode() -> str | None:
    """
    Return the opt-in forced-JSON mode for the local provider.

    ``json_schema``, ``json_object``, or ``none`` (off). Only meaningful when
    ``get_llm_provider() == "local"``; other providers ignore the setting.
    """
    value = os.getenv(LOCAL_LLM_FORCE_JSON_ENV, "").strip().lower()
    if value in _FORCE_JSON_SCHEMA_VALUES:
        return "json_schema"
    if value in _FORCE_JSON_STATIC_SCHEMA_VALUES:
        return "json_schema_static"
    if value in _FORCE_JSON_OBJECT_VALUES:
        return "json_object"
    return None


def dynamic_turn_schema_enabled() -> bool:
    """True when compound turns should send the per-turn locked-verb schema.

    Only for the local provider with ``LOCAL_LLM_FORCE_JSON=json_schema``.
    """
    return get_llm_provider() == PROVIDER_LOCAL and local_force_json_mode() == "json_schema"


# Per-turn schemas built alongside a prompt (Session.build_prompt), keyed by a
# hash of the prompt text, so existing callers of ``get_compound_turn(prompt)``
# (Studio, scripts) pick up the locked-verb schema without signature changes.
_TURN_SCHEMA_CACHE_MAX = 32
_turn_schema_cache: OrderedDict[str, dict] = OrderedDict()
_turn_schema_lock = threading.Lock()


def _prompt_key(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def remember_turn_schema(prompt: str, schema: dict | None) -> None:
    """Associate a per-turn response schema with *prompt* (None clears it)."""
    key = _prompt_key(prompt)
    with _turn_schema_lock:
        _turn_schema_cache.pop(key, None)
        if schema is None:
            return
        _turn_schema_cache[key] = schema
        while len(_turn_schema_cache) > _TURN_SCHEMA_CACHE_MAX:
            _turn_schema_cache.popitem(last=False)


def lookup_turn_schema(prompt: str) -> dict | None:
    """Return the per-turn schema remembered for *prompt*, if any."""
    with _turn_schema_lock:
        return _turn_schema_cache.get(_prompt_key(prompt))


def clear_turn_schemas() -> None:
    with _turn_schema_lock:
        _turn_schema_cache.clear()


def _static_json_schema_format(schema: type[BaseModel]) -> dict:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": schema.__name__,
            "schema": schema.model_json_schema(),
        },
    }


def build_response_format(
    schema: type[BaseModel],
    response_schema: dict | None = None,
) -> dict:
    """
    Response format for structured turns.

    Default: ``json_object`` (unchanged). For the local provider with
    ``LOCAL_LLM_FORCE_JSON=json_schema``: send *response_schema* (the per-turn
    locked-verb schema) when given, else the Pydantic model's static JSON
    schema. ``json_schema_static`` always sends the static schema. Servers that
    support it (Ollama's OpenAI-compatible endpoint, llama.cpp, vLLM) constrain
    decoding to that shape. Other providers always get ``json_object``.
    """
    if get_llm_provider() != PROVIDER_LOCAL:
        return {"type": "json_object"}
    mode = local_force_json_mode()
    if mode == "json_schema_static":
        return _static_json_schema_format(schema)
    if mode != "json_schema":
        return {"type": "json_object"}
    if isinstance(response_schema, dict) and response_schema:
        from campaign_rpg_engine.llm.turn_schema import LOCKED_TURN_SCHEMA_NAME

        return {
            "type": "json_schema",
            "json_schema": {
                "name": LOCKED_TURN_SCHEMA_NAME,
                "schema": response_schema,
            },
        }
    return _static_json_schema_format(schema)


def _assert_prompt_within_budget(prompt: str) -> None:
    over, estimate, limit = prompt_exceeds_max_input(prompt)
    if over:
        raise PromptTooLargeError(estimate, limit)


def _strip_json_wrapper(content: str) -> str:
    content = content.strip()
    if content.startswith("```"):
        content = content.split("\n", 1)[1] if "\n" in content else content
        if content.endswith("```"):
            content = content[:-3].strip()
    return content


def _looks_like_missing_leading_brace(content: str) -> bool:
    """Featherless DeepSeek Flash often returns object bodies without the opening ``{``."""
    text = content.strip()
    return bool(text) and not text.startswith("{") and text.endswith("}")


def _parse_structured_json(schema: type[T], content: str) -> tuple[T, str]:
    """Parse JSON into *schema*; retry once with a leading ``{`` if needed.

    Returns ``(parsed, content_used)``. On final failure raises ``LLMParseError``
    with the original *content* as ``raw_response``.
    """
    try:
        return schema.model_validate_json(content), content
    except ValidationError as first_exc:
        if not _looks_like_missing_leading_brace(content):
            raise LLMParseError(
                f"ERR:INVALID_JSON: {first_exc}",
                raw_response=content,
            ) from first_exc
        repaired = "{" + content.lstrip()
        try:
            return schema.model_validate_json(repaired), repaired
        except ValidationError as second_exc:
            raise LLMParseError(
                f"ERR:INVALID_JSON: {second_exc}",
                raw_response=content,
            ) from second_exc


def get_structured_turn(
    prompt: str,
    schema: type[T],
    model: str | None = None,
    temperature: float = 0.7,
    response_schema: dict | None = None,
) -> LLMResponse:
    """Send prompt to LLM and parse JSON into the given Pydantic schema.

    *response_schema* is an optional JSON Schema dict to send instead of the
    model's static schema (local provider json_schema mode only); the reply is
    still parsed and validated with *schema*.
    """
    _assert_prompt_within_budget(prompt)
    client = get_llm_client()
    model = resolve_llm_model(model)

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=temperature,
            response_format=build_response_format(schema, response_schema),
        )
    except Exception as exc:
        _reraise_classified_api_error(exc)

    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("LLM returned empty content")

    content = _strip_json_wrapper(content)
    parsed, content = _parse_structured_json(schema, content)

    usage = getattr(response, "usage", None)
    prompt_tokens = getattr(usage, "prompt_tokens", None) if usage else None
    completion_tokens = getattr(usage, "completion_tokens", None) if usage else None
    total_tokens = getattr(usage, "total_tokens", None) if usage else None

    return LLMResponse(
        parsed=parsed,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        model=model,
        raw_response=content,
    )


def get_text_completion(
    prompt: str,
    model: str | None = None,
    temperature: float = 0.7,
) -> LLMResponse:
    """Send prompt to LLM; entire message content is the response text."""
    _assert_prompt_within_budget(prompt)
    client = get_llm_client()
    model = resolve_llm_model(model)

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=temperature,
        )
    except Exception as exc:
        _reraise_classified_api_error(exc)

    content = response.choices[0].message.content
    if not content or not content.strip():
        raise RuntimeError("LLM returned empty content")

    text = content.strip()
    usage = getattr(response, "usage", None)
    prompt_tokens = getattr(usage, "prompt_tokens", None) if usage else None
    completion_tokens = getattr(usage, "completion_tokens", None) if usage else None
    total_tokens = getattr(usage, "total_tokens", None) if usage else None

    return LLMResponse(
        parsed=text,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        model=model,
        raw_response=text,
    )


def get_compound_turn(
    prompt: str,
    *,
    response_schema: dict | None = None,
    **kwargs,
) -> LLMResponse:
    """Run one compound turn.

    With the local provider in ``json_schema`` mode, the per-turn locked-verb
    schema is sent: *response_schema* if given, else the one
    ``Session.build_prompt`` remembered for this exact prompt, else the static
    ``AgentCompoundTurn`` schema (fallback).
    """
    from campaign_rpg_engine.llm.schemas import AgentCompoundTurn

    if response_schema is None and dynamic_turn_schema_enabled():
        response_schema = lookup_turn_schema(prompt)
    return get_structured_turn(
        prompt, AgentCompoundTurn, response_schema=response_schema, **kwargs
    )
