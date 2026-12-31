"""
client.py

LLM client for OpenAI-compatible providers (OpenRouter, Featherless, local).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, TypeVar

from dotenv import load_dotenv
from openai import APITimeoutError, OpenAI
from pydantic import BaseModel, ValidationError

from campaign_rpg_engine.llm.prompt_messages import PromptMessages
from campaign_rpg_engine.llm.token_estimate import prompt_exceeds_max_input
from campaign_rpg_engine.llm.types import LLMResponse

logger = logging.getLogger(__name__)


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

# Embedding models (memory search). One per provider, using that provider's key.
# Only OpenRouter has a tested default; on other providers memory search stays
# off (keyword fallback) until the matching *_EMBED_MODEL is set.
DEFAULT_OPENROUTER_EMBED_MODEL = "qwen/qwen3-embedding-8b"
# Embedding calls are small: a short limit and no retry, so a dead provider
# never stalls a turn (memory search just falls back to keyword matching).
DEFAULT_EMBED_TIMEOUT = 20.0
DEFAULT_LOCAL_EMBED_TIMEOUT = 60.0
EMBED_MODEL_ENV = {
    "openrouter": "OPENROUTER_EMBED_MODEL",
    "featherless": "FEATHERLESS_EMBED_MODEL",
    "local": "LOCAL_EMBED_MODEL",
}

# Local OpenAI-compatible servers (Ollama, LM Studio, llama.cpp, vLLM, ...).
DEFAULT_LOCAL_LLM_BASE_URL = "http://localhost:11434/v1"
# Ollama ignores the key, but the OpenAI SDK requires a non-empty api_key.
DEFAULT_LOCAL_LLM_API_KEY = "local"

# Structured output for every provider (best-effort; never filters providers).
# Default (unset / blank): json_schema, the per-turn locked-verb schema.
# LLM_FORCE_JSON = auto | default (or unset / blank)          -> per provider: plain JSON
#                                                                 for OpenRouter / Featherless,
#                                                                 per-turn locked schema for local
# LLM_FORCE_JSON = json_schema | schema | 1 | true | on | yes  -> per-turn locked schema
# LLM_FORCE_JSON = json_schema_static | static_schema | static -> static AgentCompoundTurn schema
# LLM_FORCE_JSON = json | json_object                          -> plain JSON mode
# 0 / false / off                                              -> off (plain JSON mode)
# any other (unknown) value                                    -> off (plain JSON mode)
# LOCAL_LLM_FORCE_JSON is the older local-only name, kept as a backward-compatible
# alias: it is used only when LLM_FORCE_JSON is unset or blank.
LLM_FORCE_JSON_ENV = "LLM_FORCE_JSON"
LOCAL_LLM_FORCE_JSON_ENV = "LOCAL_LLM_FORCE_JSON"
_FORCE_JSON_SCHEMA_VALUES = frozenset({"1", "true", "on", "yes", "json_schema", "schema"})
_FORCE_JSON_OBJECT_VALUES = frozenset({"json", "json_object"})
_FORCE_JSON_AUTO_VALUES = frozenset({"auto", "default"})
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


class LLMEmptyReplyError(RuntimeError):
    """The model sent back nothing. Retried once, like a reply that can't be parsed."""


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


class LLMTimeoutError(RuntimeError):
    """Raised when the provider does not answer within ``LLM_REQUEST_TIMEOUT`` seconds."""

    ERROR_CODE = "llm_request_timeout"

    def __init__(self, timeout_seconds: float | None, provider: str | None = None) -> None:
        self.timeout_seconds = timeout_seconds
        self.provider = provider
        limit = f"{timeout_seconds:g} seconds" if timeout_seconds else "the time limit"
        super().__init__(
            f"The AI provider ({provider or 'unknown'}) did not answer within {limit}. "
            "The request was cancelled so the game does not freeze. Try the turn "
            "again; if it keeps happening, try another model or raise "
            "LLM_REQUEST_TIMEOUT in settings / .env."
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
    return has_concurrency_signal and ("429" in joined or "concurrency_limit" in joined.lower())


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
    if isinstance(exc, APITimeoutError):
        raise LLMTimeoutError(get_llm_request_timeout(), get_llm_provider()) from exc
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


def resolve_embed_model() -> str | None:
    """Embedding model for the active provider, or ``None`` when there is none.

    ``OPENROUTER_EMBED_MODEL`` (default ``qwen/qwen3-embedding-8b``),
    ``FEATHERLESS_EMBED_MODEL`` or ``LOCAL_EMBED_MODEL`` (no default; the local
    one uses ``LOCAL_LLM_BASE_URL``). ``None`` means memory search falls back
    to keyword matching.
    """
    provider = get_llm_provider()
    model = os.getenv(EMBED_MODEL_ENV[provider], "").strip()
    if model:
        return model
    if provider == PROVIDER_OPENROUTER:
        return DEFAULT_OPENROUTER_EMBED_MODEL
    return None


def get_embeddings(texts: list[str]) -> list[list[float]] | None:
    """Embedding vectors for *texts* from the active provider, in order.

    Returns ``None`` when no embedding model is set for the provider. Errors
    from the provider (no key, network, unknown model) are raised to the caller.
    """
    model = resolve_embed_model()
    if model is None:
        return None
    if not texts:
        return []
    timeout = (
        DEFAULT_LOCAL_EMBED_TIMEOUT
        if get_llm_provider() == PROVIDER_LOCAL
        else DEFAULT_EMBED_TIMEOUT
    )
    try:
        client = get_llm_client().with_options(timeout=timeout, max_retries=0)
        response = client.embeddings.create(model=model, input=list(texts))
    except Exception as exc:  # noqa: BLE001 - reclassify timeouts / concurrency like chat calls
        _reraise_classified_api_error(exc)
        raise
    rows = sorted(response.data, key=lambda row: row.index)
    if len(rows) != len(texts):
        raise RuntimeError(
            f"Embedding provider returned {len(rows)} vectors for {len(texts)} texts."
        )
    return [list(row.embedding) for row in rows]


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


# Per-request time limit (seconds). Without one the OpenAI client waits up to
# 10 minutes per try, so a request the provider leaves hanging freezes the game.
LLM_REQUEST_TIMEOUT_ENV = "LLM_REQUEST_TIMEOUT"
DEFAULT_LLM_REQUEST_TIMEOUT = 90.0
# Local models on modest hardware can legitimately take minutes per turn.
DEFAULT_LOCAL_LLM_REQUEST_TIMEOUT = 300.0
# Retries after a failed try (timeouts, connection errors, 429 / 5xx). The
# OpenAI default is 2; one retry keeps the worst case to about 2x the limit.
LLM_MAX_RETRIES = 1


def get_llm_request_timeout() -> float | None:
    """Seconds to wait for one LLM request, or ``None`` for no limit.

    ``LLM_REQUEST_TIMEOUT`` overrides the default (90 s, or 300 s for the local
    provider). ``0`` / ``off`` / ``none`` disables the limit. Invalid values
    fall back to the default.
    """
    default = (
        DEFAULT_LOCAL_LLM_REQUEST_TIMEOUT
        if get_llm_provider() == PROVIDER_LOCAL
        else DEFAULT_LLM_REQUEST_TIMEOUT
    )
    raw = os.getenv(LLM_REQUEST_TIMEOUT_ENV, "").strip().lower()
    if not raw:
        return default
    if raw in ("0", "off", "none", "no", "false"):
        return None
    try:
        value = float(raw)
    except ValueError:
        return default
    if value <= 0:
        return None
    return value


# Reply length cap. Set far above any real reply (turns ~400 output tokens,
# a memory writer ~1,500), so only a runaway reaches it: on Dec 29 a turn
# reply ran to ~230,000 characters of junk and stalled the game for minutes.
# Hidden reasoning counts toward it on OpenRouter, hence the extra room.
# Turns with reasoning off get a tighter cap: the longest of ~450 real turns
# was under 400 tokens, and a runaway at 32,000 cost minutes and real money.
LLM_MAX_REPLY_TOKENS_ENV = "LLM_MAX_REPLY_TOKENS"
DEFAULT_LLM_MAX_REPLY_TOKENS = 32_000
TURN_MAX_REPLY_TOKENS = 2_000
HIGH_REASONING_MAX_REPLY_TOKENS = 64_000
REPLY_TOO_LONG_CODE = "ERR:REPLY_TOO_LONG"


def get_llm_max_reply_tokens(*, turn: bool = False) -> int | None:
    """Most output tokens one reply may use, or ``None`` for no cap.

    ``LLM_MAX_REPLY_TOKENS`` overrides the default (32,000; 64,000 when
    ``LLM_REASONING`` is ``high`` or ``xhigh``; 2,000 for a *turn* reply when
    ``LLM_REASONING`` is ``off``). ``0`` / ``off`` / ``none`` disables the cap.
    Invalid values fall back to the default.
    """
    reasoning = get_llm_reasoning()
    if reasoning in ("high", "xhigh"):
        default = HIGH_REASONING_MAX_REPLY_TOKENS
    elif turn and reasoning == "off":
        default = TURN_MAX_REPLY_TOKENS
    else:
        default = DEFAULT_LLM_MAX_REPLY_TOKENS
    raw = os.getenv(LLM_MAX_REPLY_TOKENS_ENV, "").strip().lower()
    if not raw:
        return default
    if raw in ("0", "off", "none", "no", "false"):
        return None
    try:
        value = int(float(raw))
    except ValueError:
        return default
    return value if value > 0 else None


def _reply_cap_kwargs(max_tokens: int | None) -> dict:
    """``max_tokens`` for one request: the call's own cap (a call that knows its
    reply is tiny, like the line reader) or the global one."""
    cap = max_tokens if max_tokens is not None else get_llm_max_reply_tokens()
    return {"max_tokens": int(cap)} if cap else {}


def _check_reply_length(response: object, kwargs: dict) -> None:
    """Raise when the reply was cut off by the cap (a runaway, never a real reply)."""
    try:
        choice = response.choices[0]  # type: ignore[attr-defined]
        reason = choice.finish_reason
    except (AttributeError, IndexError, TypeError):
        return
    if reason == "length" and "max_tokens" in kwargs:
        content = getattr(getattr(choice, "message", None), "content", None) or ""
        raise LLMParseError(
            f"{REPLY_TOO_LONG_CODE}: the model's reply ran past {kwargs['max_tokens']:,} tokens "
            f"and was cut off ({LLM_MAX_REPLY_TOKENS_ENV}); nothing was applied. "
            "This is a runaway reply; trying again usually works.",
            raw_response=content[:2000],
        )


def _client_limits() -> dict:
    return {"timeout": get_llm_request_timeout(), "max_retries": LLM_MAX_RETRIES}


def get_llm_client() -> OpenAI:
    """Return an OpenAI client for the configured provider."""
    provider = get_llm_provider()
    if provider == PROVIDER_LOCAL:
        api_key = (os.getenv("LOCAL_LLM_API_KEY") or "").strip() or DEFAULT_LOCAL_LLM_API_KEY
        return OpenAI(
            base_url=get_local_llm_base_url(),
            api_key=api_key,
            **_client_limits(),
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
            **_client_limits(),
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
        **_client_limits(),
    )


FORCE_JSON_OFF = "off"
FORCE_JSON_AUTO = "auto"
# Setting used when neither LLM_FORCE_JSON nor LOCAL_LLM_FORCE_JSON is set (or both blank).
# "auto" resolves per provider (see :func:`auto_force_json_mode`).
FORCE_JSON_DEFAULT = FORCE_JSON_AUTO
FORCE_JSON_MODES: tuple[str, ...] = ("auto", "off", "json", "json_schema", "json_schema_static")


def _force_json_setting_value() -> str:
    """Raw setting text: ``LLM_FORCE_JSON`` if set and non-blank, else ``LOCAL_LLM_FORCE_JSON``."""
    value = os.getenv(LLM_FORCE_JSON_ENV, "").strip()
    if value:
        return value
    return os.getenv(LOCAL_LLM_FORCE_JSON_ENV, "").strip()


def auto_force_json_mode(provider: str | None = None) -> str:
    """Mode that ``auto`` resolves to for *provider* (default: the active provider).

    Local servers get the per-turn locked schema (small models need it to stay
    on valid actions). Hosted providers get plain JSON mode: in DeepSeek tests on
    OpenRouter the locked schema caused cut-off replies, and some providers
    count the schema as prompt tokens placed before the messages, which costs
    tokens and breaks prompt caching whenever the room changes.
    """
    provider = provider or get_llm_provider()
    if provider == PROVIDER_LOCAL:
        return "json_schema"
    return "json"


def get_llm_force_json_setting() -> str:
    """Return the setting as chosen: ``auto`` (default), ``off``, ``json``, ``json_schema``
    or ``json_schema_static``.

    Reads ``LLM_FORCE_JSON``; if that is unset or blank, falls back to the older
    ``LOCAL_LLM_FORCE_JSON``. Unknown values mean ``off``.
    """
    value = _force_json_setting_value().lower()
    if not value:
        return FORCE_JSON_DEFAULT
    canonical = normalize_llm_force_json(value)
    return FORCE_JSON_OFF if canonical is None else canonical


def get_llm_force_json() -> str:
    """Return the effective structured-output mode: ``off``, ``json``, ``json_schema``
    or ``json_schema_static``.

    Same as :func:`get_llm_force_json_setting`, except ``auto`` (the default when
    nothing is set) is resolved for the active provider: ``json`` for OpenRouter
    and Featherless, ``json_schema`` for local. Explicit ``off`` (also
    ``0``/``false``/``no``/``none``) and ``json`` select plain JSON mode.
    """
    setting = get_llm_force_json_setting()
    if setting == FORCE_JSON_AUTO:
        return auto_force_json_mode()
    return setting


def normalize_llm_force_json(mode: str) -> str | None:
    """Canonical mode for *mode* (accepts the documented aliases), or None if unknown."""
    value = str(mode).strip().lower()
    if value in ("", "0", "false", "no", "off", "none"):
        return FORCE_JSON_OFF
    if value in _FORCE_JSON_AUTO_VALUES:
        return FORCE_JSON_AUTO
    if value in _FORCE_JSON_SCHEMA_VALUES:
        return "json_schema"
    if value in _FORCE_JSON_STATIC_SCHEMA_VALUES:
        return "json_schema_static"
    if value in _FORCE_JSON_OBJECT_VALUES:
        return "json"
    return None


def set_llm_force_json(mode: str) -> None:
    """Set the process-wide structured-output mode (Studio Settings / tests).

    Writes the canonical value to ``LLM_FORCE_JSON``, which takes precedence over
    ``LOCAL_LLM_FORCE_JSON``. Raises ``ValueError`` for unknown values.
    """
    canonical = normalize_llm_force_json(mode)
    if canonical is None:
        raise ValueError(
            f"Unknown structured-output mode {mode!r}; use one of {', '.join(FORCE_JSON_MODES)}."
        )
    os.environ[LLM_FORCE_JSON_ENV] = canonical


# Reasoning (hidden thinking tokens) for OpenRouter reasoning models such as
# deepseek/deepseek-v4-flash, which reasons at "high" effort by default.
# LLM_REASONING = default (or unset / blank / unknown) -> send nothing; provider default
# LLM_REASONING = off (or none)                        -> reasoning {"effort": "none"}
# LLM_REASONING = low | medium | high | xhigh          -> reasoning {"effort": <value>}
# Sent best-effort as extra_body only for OpenRouter; never with provider routing or
# require_parameters, so providers are never filtered. Featherless and local: not sent.
LLM_REASONING_ENV = "LLM_REASONING"
REASONING_DEFAULT = "default"
REASONING_MODES: tuple[str, ...] = ("default", "off", "low", "medium", "high", "xhigh")
_REASONING_OFF_VALUES = frozenset({"off", "none", "0", "false", "no", "disabled"})


def normalize_llm_reasoning(mode: str) -> str | None:
    """Canonical reasoning mode for *mode* (``none`` means ``off``), or None if unknown."""
    value = str(mode).strip().lower()
    if value in ("", "default", "auto", "provider"):
        return REASONING_DEFAULT
    if value in _REASONING_OFF_VALUES:
        return "off"
    if value in ("low", "medium", "high", "xhigh"):
        return value
    return None


def get_llm_reasoning() -> str:
    """Return the reasoning mode: ``default``, ``off``, ``low``, ``medium``, ``high`` or ``xhigh``.

    Reads ``LLM_REASONING``. Unset, blank or unknown values mean ``default``
    (send nothing, keep the provider default).
    """
    value = os.getenv(LLM_REASONING_ENV, "").strip()
    if not value:
        return REASONING_DEFAULT
    canonical = normalize_llm_reasoning(value)
    return canonical if canonical is not None else REASONING_DEFAULT


def set_llm_reasoning(mode: str) -> None:
    """Set the process-wide reasoning mode (Studio Settings / tests).

    Writes the canonical value to ``LLM_REASONING``. Raises ``ValueError`` for unknown values.
    """
    canonical = normalize_llm_reasoning(mode)
    if canonical is None:
        raise ValueError(
            f"Unknown reasoning mode {mode!r}; use one of {', '.join(REASONING_MODES)}."
        )
    os.environ[LLM_REASONING_ENV] = canonical


def build_reasoning_extra_body() -> dict | None:
    """``extra_body`` for the reasoning setting, or None when nothing should be sent.

    Only OpenRouter gets it, and only when ``LLM_REASONING`` is not ``default``.
    ``off`` maps to effort ``none``. Never contains provider routing or
    ``require_parameters``.
    """
    if get_llm_provider() != PROVIDER_OPENROUTER:
        return None
    mode = get_llm_reasoning()
    if mode == REASONING_DEFAULT:
        return None
    effort = "none" if mode == "off" else mode
    return {"reasoning": {"effort": effort}}


# OpenRouter sticky routing: requests that share an ``x-session-id`` header go to
# the same provider while it stays up, so that provider's prompt cache is reused.
# Without it OpenRouter keys stickiness on the first system + first user message,
# and the user message (memory, vision) changes every turn, so it never sticks.
# This does not filter providers or turn off fallbacks. ``provider.order``
# disables stickiness, so it is sent only when the user sets OPENROUTER_PROVIDER
# (their chosen provider then gets every turn first, so its cache is reused). One id per process by default;
# hosts may call ``set_llm_session_id`` (e.g. per game) or pass "" to send none.
OPENROUTER_SESSION_HEADER = "x-session-id"
_OPENROUTER_SESSION_ID_MAX = 256
_llm_session_id: str | None = None


def get_llm_session_id() -> str:
    """Return the OpenRouter session id (created on first use; "" means send none)."""
    global _llm_session_id
    if _llm_session_id is None:
        _llm_session_id = f"campaign-{uuid.uuid4().hex}"
    return _llm_session_id


def set_llm_session_id(session_id: str | None) -> None:
    """Set the OpenRouter session id. None makes a new random id; "" sends none."""
    global _llm_session_id
    if session_id is None:
        _llm_session_id = f"campaign-{uuid.uuid4().hex}"
    else:
        _llm_session_id = str(session_id).strip()[:_OPENROUTER_SESSION_ID_MAX]


def build_openrouter_session_headers() -> dict | None:
    """``extra_headers`` with the session id, OpenRouter only; None otherwise."""
    if get_llm_provider() != PROVIDER_OPENROUTER:
        return None
    session_id = get_llm_session_id()
    if not session_id:
        return None
    return {OPENROUTER_SESSION_HEADER: session_id}


# Optional preferred OpenRouter provider(s), e.g. OPENROUTER_PROVIDER=parasail or
# "parasail,deepinfra". Empty (default): nothing is sent and OpenRouter picks as
# usual (with sticky routing). When set, those providers are tried first, in
# order, and fallbacks to every other provider stay on, so nothing is filtered
# and a provider outage never breaks the game. The user's choice only.
OPENROUTER_PROVIDER_ENV = "OPENROUTER_PROVIDER"


_provider_choice: list[str] | None = None
_last_provider: str | None = None


def set_openrouter_provider_order(order: list[str] | None) -> None:
    """Choose the preferred provider(s) at runtime (a host's settings menu).
    None goes back to ``OPENROUTER_PROVIDER``; [] means let OpenRouter choose
    (sticky routing), whatever the env says. Fallbacks always stay on."""
    global _provider_choice
    _provider_choice = None if order is None else [str(p).strip() for p in order if str(p).strip()]


def get_openrouter_provider_order() -> list[str]:
    """The runtime choice, else provider slugs from ``OPENROUTER_PROVIDER``
    (comma-separated), else []."""
    if _provider_choice is not None:
        return list(_provider_choice)
    raw = os.getenv(OPENROUTER_PROVIDER_ENV, "")
    return [part.strip() for part in raw.split(",") if part.strip()]


def _note_provider(response: Any) -> str | None:
    """Remember which provider answered (OpenRouter adds ``provider`` to replies)."""
    global _last_provider
    provider = getattr(response, "provider", None)
    if provider is None:
        extra = getattr(response, "model_extra", None) or {}
        provider = extra.get("provider") if isinstance(extra, dict) else None
    if isinstance(provider, str) and provider.strip():
        _last_provider = provider.strip()
        return _last_provider
    return None


def last_llm_provider() -> str | None:
    """The provider that answered the most recent call (also for broken replies)."""
    return _last_provider


def _per_million(value: Any) -> float | None:
    try:
        return float(value) * 1_000_000
    except (TypeError, ValueError):
        return None


def list_openrouter_endpoints(model: str | None = None, *, timeout: float = 20.0) -> list[dict]:
    """Every provider OpenRouter offers for *model* (default: the configured
    one), with prices in USD per million tokens. Read-only: nothing is chosen."""
    import httpx

    model = resolve_llm_model(model)
    key = os.getenv("OPENROUTER_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    reply = httpx.get(
        f"https://openrouter.ai/api/v1/models/{model}/endpoints", headers=headers, timeout=timeout
    )
    reply.raise_for_status()
    rows = []
    for endpoint in (reply.json().get("data") or {}).get("endpoints") or []:
        pricing = endpoint.get("pricing") or {}
        rows.append(
            {
                "tag": endpoint.get("tag") or "",
                "provider_name": endpoint.get("provider_name") or "",
                "quantization": endpoint.get("quantization") or "unknown",
                "caches": bool(endpoint.get("supports_implicit_caching"))
                or pricing.get("input_cache_read") is not None,
                "input": _per_million(pricing.get("prompt")),
                "output": _per_million(pricing.get("completion")),
                "cache_read": _per_million(pricing.get("input_cache_read")),
                "uptime_1d": endpoint.get("uptime_last_1d"),
                "status": endpoint.get("status"),
            }
        )
    return rows


def turn_cost(
    row: dict, cache_share: float, prompt_tokens: int = 4000, completion_tokens: int = 250
) -> float | None:
    """Estimated USD for one turn on this provider when *cache_share* (0-1) of the
    prompt is read from cache. A provider that doesn't cache pays full price."""
    if row.get("input") is None or row.get("output") is None:
        return None
    share = max(0.0, min(1.0, float(cache_share))) if row.get("caches") else 0.0
    cache_price = row["cache_read"] if row.get("cache_read") is not None else row["input"]
    prompt_cost = prompt_tokens * (row["input"] * (1 - share) + cache_price * share)
    return (prompt_cost + completion_tokens * row["output"]) / 1_000_000


def build_provider_extra_body() -> dict | None:
    """``extra_body`` preferring the chosen OpenRouter provider(s), or None."""
    if get_llm_provider() != PROVIDER_OPENROUTER:
        return None
    order = get_openrouter_provider_order()
    if not order:
        return None
    return {"provider": {"order": order, "allow_fallbacks": True}}


def _openrouter_request_kwargs() -> dict:
    kwargs: dict = {}
    extra = {**(build_reasoning_extra_body() or {}), **(build_provider_extra_body() or {})}
    if extra:
        kwargs["extra_body"] = extra
    headers = build_openrouter_session_headers()
    if headers is not None:
        kwargs["extra_headers"] = headers
    return kwargs


def _usage_detail(usage: object, details_name: str, field: str) -> int | None:
    """Read ``usage.<details_name>.<field>`` safely (attribute or dict shapes)."""
    if usage is None:
        return None
    details = (
        usage.get(details_name) if isinstance(usage, dict) else getattr(usage, details_name, None)
    )
    if details is None:
        return None
    value = details.get(field) if isinstance(details, dict) else getattr(details, field, None)
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def usage_reasoning_tokens(usage: object) -> int | None:
    """``usage.completion_tokens_details.reasoning_tokens`` or None."""
    return _usage_detail(usage, "completion_tokens_details", "reasoning_tokens")


def usage_cached_tokens(usage: object) -> int | None:
    """``usage.prompt_tokens_details.cached_tokens`` or None."""
    return _usage_detail(usage, "prompt_tokens_details", "cached_tokens")


def local_force_json_mode() -> str | None:
    """
    Return the forced-JSON mode (back-compat name).

    ``json_schema``, ``json_schema_static``, ``json_object``, or ``None`` (off).
    Reads the provider-agnostic setting (see :func:``get_llm_force_json``).
    """
    mode = get_llm_force_json()
    if mode == "json":
        return "json_object"
    if mode == FORCE_JSON_OFF:
        return None
    return mode


def dynamic_turn_schema_enabled() -> bool:
    """True when compound turns should send the per-turn locked-verb schema.

    For the local provider and OpenRouter with ``LLM_FORCE_JSON=json_schema``
    (or the ``LOCAL_LLM_FORCE_JSON`` alias). Featherless keeps plain JSON mode.
    """
    return (
        get_llm_provider() in (PROVIDER_LOCAL, PROVIDER_OPENROUTER)
        and get_llm_force_json() == "json_schema"
    )


# Key of the object wrapper added around schemas sent to OpenRouter, because
# OpenAI-style strict mode requires an object root (the locked-verb schema's
# root is an ``anyOf``).
WRAPPED_TURN_KEY = "turn"


def wrap_schema_for_strict(schema: dict) -> dict:
    """Wrap *schema* as ``{"turn": <schema>}`` under a strict-compatible object root."""
    return {
        "type": "object",
        "properties": {WRAPPED_TURN_KEY: schema},
        "required": [WRAPPED_TURN_KEY],
        "additionalProperties": False,
    }


def schema_is_strict_compatible(schema: object) -> bool:
    """True if *schema* meets OpenAI strict rules: every object lists all its
    properties in ``required`` and sets ``additionalProperties: false``.
    """
    if not isinstance(schema, dict):
        return True
    if schema.get("type") == "object" or "properties" in schema:
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is not False:
            return False
        if set(schema.get("required", [])) != set(props):
            return False
    for value in schema.values():
        if isinstance(value, dict):
            if not schema_is_strict_compatible(value):
                return False
        elif isinstance(value, list):
            if not all(schema_is_strict_compatible(v) for v in value if isinstance(v, dict)):
                return False
    return True


def _const_to_enum(node: object) -> object:
    """Copy *node* with every ``{"const": v}`` rewritten as ``{"enum": [v]}``.

    Same meaning; ``enum`` is on every provider's supported-keyword list, while
    ``const`` support varies between OpenRouter providers.
    """
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            if key == "const":
                out["enum"] = [value]
            else:
                out[key] = _const_to_enum(value)
        return out
    if isinstance(node, list):
        return [_const_to_enum(v) for v in node]
    return node


def _openrouter_json_schema_format(name: str, schema: dict) -> dict:
    wrapped = wrap_schema_for_strict(_const_to_enum(schema))
    return {
        "type": "json_schema",
        "json_schema": {
            "name": name,
            "strict": schema_is_strict_compatible(wrapped),
            "schema": wrapped,
        },
    }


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


# [system, user] splits built alongside a prompt (Session.build_prompt), keyed
# the same way as the turn schemas, so ``get_compound_turn(prompt)`` sends two
# chat messages without signature changes for existing callers.
_prompt_messages_cache: OrderedDict[str, PromptMessages] = OrderedDict()


def remember_prompt_messages(prompt: str, messages: PromptMessages | None) -> None:
    """Associate a system/user split with *prompt* (None clears it)."""
    key = _prompt_key(prompt)
    with _turn_schema_lock:
        _prompt_messages_cache.pop(key, None)
        if messages is None:
            return
        _prompt_messages_cache[key] = messages
        while len(_prompt_messages_cache) > _TURN_SCHEMA_CACHE_MAX:
            _prompt_messages_cache.popitem(last=False)


def lookup_prompt_messages(prompt: str) -> PromptMessages | None:
    """Return the system/user split remembered for *prompt*, if any."""
    with _turn_schema_lock:
        return _prompt_messages_cache.get(_prompt_key(prompt))


def clear_prompt_messages() -> None:
    with _turn_schema_lock:
        _prompt_messages_cache.clear()


def build_chat_messages(prompt: str | PromptMessages) -> list[dict[str, str]]:
    """Chat ``messages`` for *prompt*, the same for every provider.

    A :class:`PromptMessages` (or a prompt string built by
    ``Session.build_prompt``) becomes ``[system, user]``; any other string is
    sent as a single user message.
    """
    if isinstance(prompt, PromptMessages):
        return prompt.to_chat_messages()
    remembered = lookup_prompt_messages(prompt)
    if remembered is not None:
        return remembered.to_chat_messages()
    return [{"role": "user", "content": prompt}]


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

    ``off`` and ``json``: ``json_object`` for every provider.
    Default (setting unset, blank or ``auto``): ``json`` for OpenRouter and
    Featherless, ``json_schema`` for local.
    ``json_schema``: send *response_schema* (the per-turn locked-verb schema)
    when given, else the Pydantic model's static JSON schema.
    ``json_schema_static``: always send the static schema.

    * local: schema sent as-is (Ollama's OpenAI-compatible endpoint, llama.cpp
      and vLLM accept a root ``anyOf``); unchanged from before.
    * OpenRouter: schema wrapped as ``{"turn": <schema>}`` (strict mode needs an
      object root) with ``strict: true`` when the wrapped schema meets strict
      rules, else ``strict: false`` (the static Pydantic schema does not).
      Best-effort only: no ``provider`` routing / ``require_parameters`` is set.
    * Featherless: always ``json_object`` (no documented json_schema support).
    """
    provider = get_llm_provider()
    if provider not in (PROVIDER_LOCAL, PROVIDER_OPENROUTER):
        return {"type": "json_object"}
    mode = get_llm_force_json()
    if mode not in ("json_schema", "json_schema_static"):
        return {"type": "json_object"}
    use_dynamic = (
        mode == "json_schema" and isinstance(response_schema, dict) and bool(response_schema)
    )
    if provider == PROVIDER_LOCAL:
        if not use_dynamic:
            return _static_json_schema_format(schema)
        from campaign_rpg_engine.llm.turn_schema import LOCKED_TURN_SCHEMA_NAME

        return {
            "type": "json_schema",
            "json_schema": {
                "name": LOCKED_TURN_SCHEMA_NAME,
                "schema": response_schema,
            },
        }
    if not use_dynamic:
        return _openrouter_json_schema_format(schema.__name__, schema.model_json_schema())
    from campaign_rpg_engine.llm.turn_schema import LOCKED_TURN_SCHEMA_NAME

    return _openrouter_json_schema_format(LOCKED_TURN_SCHEMA_NAME, response_schema)


def _assert_prompt_within_budget(prompt: str) -> None:
    over, estimate, limit = prompt_exceeds_max_input(prompt)
    if over:
        raise PromptTooLargeError(estimate, limit)


def _assert_messages_within_budget(messages: list[dict[str, str]]) -> None:
    """Budget check over every message (system + user both count)."""
    _assert_prompt_within_budget("\n\n".join(m.get("content") or "" for m in messages))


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


def unwrap_wrapped_turn(content: str) -> str:
    """Unwrap ``{"turn": {...}}`` replies produced by the OpenRouter wrapper.

    Returns the inner turn as JSON text. Anything else (a flat turn from a
    provider that ignored the schema, invalid JSON, a ``turn`` key next to other
    keys) is returned unchanged, so both wrapped and flat replies parse.
    """
    try:
        data = json.loads(content)
    except ValueError:
        return content
    if (
        isinstance(data, dict)
        and list(data) == [WRAPPED_TURN_KEY]
        and isinstance(data[WRAPPED_TURN_KEY], dict)
    ):
        return json.dumps(data[WRAPPED_TURN_KEY])
    return content


def _response_format_is_wrapped(response_format: object) -> bool:
    if not isinstance(response_format, dict) or response_format.get("type") != "json_schema":
        return False
    inner = response_format.get("json_schema", {}).get("schema", {})
    return isinstance(inner, dict) and list(inner.get("properties", {})) == [WRAPPED_TURN_KEY]


def _parse_structured_json(
    schema: type[T], content: str, *, unwrap: bool = False, salvage: bool = False
) -> tuple[T, str]:
    """Parse JSON into *schema*; retry once with a leading ``{`` if needed.

    With *unwrap*, a wrapped ``{"turn": {...}}`` reply is unwrapped first (flat
    replies still parse). With *salvage* (the last try at a turn), a turn whose
    only problem is its action keeps the rest
    (:func:`~campaign_rpg_engine.llm.schemas.salvage_turn_with_broken_action`).
    Returns ``(parsed, content_used)``. On final failure
    raises ``LLMParseError`` with the original *content* as ``raw_response``.
    """
    candidate = unwrap_wrapped_turn(content) if unwrap else content
    try:
        return schema.model_validate_json(candidate), candidate
    except ValidationError as first_exc:
        from campaign_rpg_engine.llm.schemas import (
            AgentCompoundTurn,
            salvage_turn_with_broken_action,
        )

        if salvage and schema is AgentCompoundTurn:
            salvaged = salvage_turn_with_broken_action(candidate)
            if salvaged is not None:
                return salvaged, candidate  # type: ignore[return-value]
        if not _looks_like_missing_leading_brace(content):
            raise LLMParseError(
                f"ERR:INVALID_JSON: {first_exc}",
                raw_response=content,
            ) from first_exc
        repaired = "{" + content.lstrip()
        if unwrap:
            repaired = unwrap_wrapped_turn(repaired)
        try:
            return schema.model_validate_json(repaired), repaired
        except ValidationError as second_exc:
            raise LLMParseError(
                f"ERR:INVALID_JSON: {second_exc}",
                raw_response=content,
            ) from second_exc


def _retry_once(
    call: Callable[[], LLMResponse],
    what: str,
    retry_call: Callable[[Exception], LLMResponse] | None = None,
) -> LLMResponse:
    """Run *call*; if the reply is bad (can't be parsed, cut off by the cap, or
    empty), ask once more: with *retry_call(first_error)* when given (so the
    second ask can say what went wrong), else *call* again. Network errors,
    timeouts and rate limits are retried by the client itself
    (``LLM_MAX_RETRIES``); a prompt that's too big is not retried (the same
    prompt would fail again)."""
    try:
        return call()
    except (LLMParseError, LLMEmptyReplyError) as exc:
        first: Exception = exc
        logger.warning("%s: bad AI reply, trying once more (%s)", what, str(first)[:200])
    try:
        response = retry_call(first) if retry_call is not None else call()
        response.retried = True
        return response
    except LLMParseError as second:
        raise LLMParseError(
            f"{second} (failed twice)", raw_response=second.raw_response
        ) from second
    except LLMEmptyReplyError as second:
        raise LLMEmptyReplyError(f"{second} (failed twice)") from second


def get_structured_turn(
    prompt: str | PromptMessages,
    schema: type[T],
    model: str | None = None,
    temperature: float = 0.7,
    response_schema: dict | None = None,
    max_tokens: int | None = None,
    retry_bad_reply: bool = True,
) -> LLMResponse:
    """Send prompt to LLM and parse JSON into the given Pydantic schema.

    A bad reply (invalid JSON, ``ERR:REPLY_TOO_LONG``, empty) is asked for once
    more; if the second one is bad too, its error is raised with
    "(failed twice)". See :func:`_structured_turn_once`. With
    *retry_bad_reply* False the first bad reply's error is raised as is.
    """

    def call(p: str | PromptMessages = prompt, *, last: bool = False) -> LLMResponse:
        return _structured_turn_once(
            p, schema, model, temperature, response_schema, max_tokens, salvage=last
        )

    # On the last try, a turn whose only problem is its action keeps its move,
    # look and say (Dave, Jan 1); the first try is asked again instead, so the
    # model gets a chance to fix the action.
    if not retry_bad_reply:
        return call(last=True)
    # The second ask says what was wrong with the first (at the very bottom of
    # the user message, so the cached system message is unchanged).
    return _retry_once(
        call,
        "turn",
        lambda first: call(with_retry_note(prompt, bad_reply_note(first)), last=True),
    )


def bad_reply_note(error: Exception) -> str:
    """One line telling the model why its last reply couldn't be used."""
    text = str(error)
    if isinstance(error, LLMEmptyReplyError):
        reason = "it was empty"
    elif "REPLY_TOO_LONG" in text:
        reason = "it was too long"
    else:
        found = re.findall(r"ERR:[A-Z_]+: ([^\n\[]+)", text)
        reasons = [r.strip().rstrip(".") for r in found if "validation error" not in r]
        reason = reasons[-1] if reasons else "it was not a valid JSON object in the format above"
    return f"Your last reply couldn't be used: {reason}. Reply again with one valid JSON object."


def with_retry_note(prompt: str | PromptMessages, note: str) -> str | PromptMessages:
    """*prompt* with *note* added at the very bottom of the user message."""
    messages = prompt if isinstance(prompt, PromptMessages) else lookup_prompt_messages(prompt)
    if messages is None:
        return f"{prompt}\n\n{note}"
    return PromptMessages(
        system=messages.system, user=f"{messages.user}\n\n{note}" if messages.user else note
    )


def _structured_turn_once(
    prompt: str | PromptMessages,
    schema: type[T],
    model: str | None = None,
    temperature: float = 0.7,
    response_schema: dict | None = None,
    max_tokens: int | None = None,
    salvage: bool = False,
) -> LLMResponse:
    """Send prompt to LLM and parse JSON into the given Pydantic schema.

    *salvage*: see :func:`_parse_structured_json`. *max_tokens* caps this reply (default: :func:`get_llm_max_reply_tokens`); a
    reply cut off by the cap raises ``LLMParseError`` (``ERR:REPLY_TOO_LONG``).

    *response_schema* is an optional JSON Schema dict to send instead of the
    model's static schema (local provider json_schema mode only); the reply is
    still parsed and validated with *schema*.

    *prompt* is sent as ``[system, user]`` when it is a :class:`PromptMessages`
    or a string built by ``Session.build_prompt`` (see :func:`build_chat_messages`).
    """
    messages = build_chat_messages(prompt)
    _assert_messages_within_budget(messages)
    client = get_llm_client()
    model = resolve_llm_model(model)
    response_format = build_response_format(schema, response_schema)
    cap = _reply_cap_kwargs(max_tokens)

    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            response_format=response_format,
            **cap,
            **_openrouter_request_kwargs(),
        )
    except Exception as exc:
        _reraise_classified_api_error(exc)
    provider = _note_provider(response)
    _check_reply_length(response, cap)

    content = response.choices[0].message.content
    if not content:
        raise LLMEmptyReplyError("LLM returned empty content")

    content = _strip_json_wrapper(content)
    parsed, content = _parse_structured_json(
        schema, content, unwrap=_response_format_is_wrapped(response_format), salvage=salvage
    )

    usage = getattr(response, "usage", None)
    prompt_tokens = getattr(usage, "prompt_tokens", None) if usage else None
    completion_tokens = getattr(usage, "completion_tokens", None) if usage else None
    total_tokens = getattr(usage, "total_tokens", None) if usage else None
    reasoning_tokens = usage_reasoning_tokens(usage)
    cached_tokens = usage_cached_tokens(usage)

    return LLMResponse(
        parsed=parsed,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        reasoning_tokens=reasoning_tokens,
        cached_tokens=cached_tokens,
        model=model,
        raw_response=content,
        provider=provider,
    )


def get_text_completion(
    prompt: str,
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int | None = None,
) -> LLMResponse:
    """Send prompt to LLM; entire message content is the response text.

    A bad reply (cut off by the cap, or empty) is asked for once more. See
    :func:`_text_completion_once`.
    """
    return _retry_once(
        lambda: _text_completion_once(prompt, model, temperature, max_tokens), "text"
    )


def _text_completion_once(
    prompt: str,
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int | None = None,
) -> LLMResponse:
    """Send prompt to LLM; entire message content is the response text.

    *max_tokens* caps this reply (default: :func:`get_llm_max_reply_tokens`); a
    reply cut off by the cap raises ``LLMParseError`` (``ERR:REPLY_TOO_LONG``).
    """
    messages = build_chat_messages(prompt)
    _assert_messages_within_budget(messages)
    client = get_llm_client()
    model = resolve_llm_model(model)
    cap = _reply_cap_kwargs(max_tokens)

    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            **cap,
            **_openrouter_request_kwargs(),
        )
    except Exception as exc:
        _reraise_classified_api_error(exc)
    provider = _note_provider(response)
    _check_reply_length(response, cap)

    content = response.choices[0].message.content
    if not content or not content.strip():
        raise LLMEmptyReplyError("LLM returned empty content")

    text = content.strip()
    usage = getattr(response, "usage", None)
    prompt_tokens = getattr(usage, "prompt_tokens", None) if usage else None
    completion_tokens = getattr(usage, "completion_tokens", None) if usage else None
    total_tokens = getattr(usage, "total_tokens", None) if usage else None
    reasoning_tokens = usage_reasoning_tokens(usage)
    cached_tokens = usage_cached_tokens(usage)

    return LLMResponse(
        parsed=text,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        reasoning_tokens=reasoning_tokens,
        cached_tokens=cached_tokens,
        model=model,
        raw_response=text,
        provider=provider,
    )


def get_compound_turn(
    prompt: str | PromptMessages,
    *,
    response_schema: dict | None = None,
    **kwargs,
) -> LLMResponse:
    """Run one compound turn.

    With the local provider or OpenRouter in ``json_schema`` mode, the per-turn
    schema is sent: *response_schema* if given, else the one
    ``Session.build_prompt`` remembered for this exact prompt, else the static
    ``AgentCompoundTurn`` schema (fallback).
    """
    from campaign_rpg_engine.llm.schemas import AgentCompoundTurn

    if response_schema is None and dynamic_turn_schema_enabled():
        key = prompt.combined() if isinstance(prompt, PromptMessages) else prompt
        response_schema = lookup_turn_schema(key)
    if kwargs.get("max_tokens") is None:
        kwargs["max_tokens"] = get_llm_max_reply_tokens(turn=True)
    return get_structured_turn(prompt, AgentCompoundTurn, response_schema=response_schema, **kwargs)
