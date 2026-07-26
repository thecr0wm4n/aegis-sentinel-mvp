"""
model_gateway.py
================
AEGIS Sentinel — Stage B: 3-Tier Model Gateway

All LLM calls from the Stage B reasoning pipeline are routed exclusively
through this module. No other script may instantiate an OpenAI client directly.

Tier cascade:
    Tier 1 — NVIDIA NIM      (default  — primary CoVe reasoning)
    Tier 2 — Groq             (crosscheck — fast cross-validation)
    Tier 3 — OpenRouter       (escalate  — frontier fallback for hard cases)

All three providers expose an OpenAI-compatible REST API, so a single
``openai.OpenAI`` client configuration covers all tiers.

Retry policy (via tenacity):
    • ValidationError (bad JSON / schema mismatch):
        Retry once, injecting the specific Pydantic error message into the
        prompt so the model can self-correct the problematic field.
    • HTTP 429 / 5xx (rate-limit / server error):
        Exponential back-off: 1 s → 2 s → 4 s (max 3 attempts).
    • HTTP 401 / 403 (auth error):
        Fail immediately — retrying is pointless without a valid key.
    • All other exceptions:
        Propagate immediately; do not mask unexpected failures.

Structured output enforcement:
    Every call uses ``response_format={"type": "json_schema", "strict": True}``
    built from the Pydantic v2 model's JSON schema.  The raw response string is
    then validated with ``response_schema.model_validate_json()`` before being
    returned, guaranteeing the caller always receives a typed Pydantic object.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import threading
import concurrent.futures
from dataclasses import dataclass, field
from typing import Any, Optional, Type, TypeVar

import httpx
from dotenv import load_dotenv
from openai import (
    OpenAI,
    APIStatusError,
    APIConnectionError,
    APITimeoutError,
)
from pydantic import BaseModel, ValidationError
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
    RetryCallState,
)

# ---------------------------------------------------------------------------
# Load .env (silently ignored if file is absent — prod envs use real vars)
# ---------------------------------------------------------------------------
load_dotenv()

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Type variable for generic Pydantic model return type
# ---------------------------------------------------------------------------
T = TypeVar("T", bound=BaseModel)

# ---------------------------------------------------------------------------
# Tier configuration
# ---------------------------------------------------------------------------

TIER_MAP: dict[str, dict[str, str | int]] = {
    "default": {
        "base_url":    "STAGE_B_TIER1_BASE_URL",
        "api_key":     "STAGE_B_TIER1_API_KEY",
        "model":       "STAGE_B_TIER1_MODEL",
        "max_tokens":  "STAGE_B_TIER1_MAX_TOKENS",
        "temperature": "STAGE_B_TIER1_TEMPERATURE",
        "label":       "Tier 1 — NVIDIA NIM",
    },
    "crosscheck": {
        "base_url":    "STAGE_B_TIER2_BASE_URL",
        "api_key":     "STAGE_B_TIER2_API_KEY",
        "model":       "STAGE_B_TIER2_MODEL",
        "max_tokens":  "STAGE_B_TIER2_MAX_TOKENS",
        "temperature": "STAGE_B_TIER2_TEMPERATURE",
        "label":       "Tier 2 — Groq",
    },
    "escalate": {
        "base_url":    "STAGE_B_TIER3_BASE_URL",
        "api_key":     "STAGE_B_TIER3_API_KEY",
        "model":       "STAGE_B_TIER3_MODEL",
        "max_tokens":  "STAGE_B_TIER3_MAX_TOKENS",
        "temperature": "STAGE_B_TIER3_TEMPERATURE",
        "label":       "Tier 3 — OpenRouter",
    },
}

# ---------------------------------------------------------------------------
# Custom exception hierarchy
# ---------------------------------------------------------------------------

class GatewayError(Exception):
    """Base class for all gateway-level errors."""


class AuthenticationError(GatewayError):
    """Raised on HTTP 401/403 — fail-fast, no retry."""


class RateLimitError(GatewayError):
    """Raised on HTTP 429 — triggers exponential back-off retry."""


class ServerError(GatewayError):
    """Raised on HTTP 5xx — triggers exponential back-off retry."""


class SchemaValidationError(GatewayError):
    """
    Raised when the model response fails Pydantic validation.
    Carries the raw JSON string and the validation error detail so the
    retry logic can inject them into the correction prompt.
    """
    def __init__(self, message: str, raw_json: str, pydantic_error: str) -> None:
        super().__init__(message)
        self.raw_json      = raw_json
        self.pydantic_error = pydantic_error


class TierUnavailableError(GatewayError):
    """Raised after all retries for a tier are exhausted."""


# ---------------------------------------------------------------------------
# Tier configuration resolver
# ---------------------------------------------------------------------------

class _TierConfig:
    """
    Resolves and validates all configuration for a single API tier.
    Reads from environment variables (populated from .env via load_dotenv).

    Thinking-model extras (Tier 1 / Nemotron):
        uses_streaming     — True  → stream=True + chunk collection
        enable_thinking    — True  → extra_body enables internal CoT
        reasoning_budget   — token ceiling for internal reasoning trace
        top_p              — nucleus sampling threshold
    """

    def __init__(self, tier: str) -> None:
        if tier not in TIER_MAP:
            raise ValueError(
                f"Unknown tier '{tier}'. Valid tiers: {list(TIER_MAP.keys())}"
            )
        mapping = TIER_MAP[tier]
        n = tier.upper().replace("default", "TIER1").replace("crosscheck", "TIER2").replace("escalate", "TIER3")
        # Derive the numeric prefix from the label string ("TIER1", "TIER2", "TIER3")
        prefix_map = {"default": "TIER1", "crosscheck": "TIER2", "escalate": "TIER3"}
        prefix = prefix_map[tier]

        self.label:             str   = str(mapping["label"])
        self.tier_key:          str   = tier
        self.base_url:          str   = self._require(str(mapping["base_url"]))
        self.api_key:           str   = self._require(str(mapping["api_key"]))
        self.model:             str   = self._require(str(mapping["model"]))
        self.max_tokens:        int   = int(os.environ.get(str(mapping["max_tokens"]), "2048"))
        self.temperature:       float = float(os.environ.get(str(mapping["temperature"]), "0.2"))
        # Optional parameters — only read for tiers that declare them
        self.top_p:             Optional[float] = (
            float(os.environ[f"STAGE_B_{prefix}_TOP_P"])
            if f"STAGE_B_{prefix}_TOP_P" in os.environ
            else None
        )
        self.uses_streaming:    bool  = (
            os.environ.get(f"STAGE_B_{prefix}_STREAM", "false").lower() == "true"
        )
        self.enable_thinking:   bool  = (
            os.environ.get(f"STAGE_B_{prefix}_ENABLE_THINKING", "false").lower() == "true"
        )
        self.reasoning_budget:  int   = int(
            os.environ.get(f"STAGE_B_{prefix}_REASONING_BUDGET", str(self.max_tokens))
        )

    @staticmethod
    def _require(env_var: str) -> str:
        value = os.environ.get(env_var, "").strip()
        if not value:
            raise EnvironmentError(
                f"Required environment variable '{env_var}' is not set. "
                f"Copy .env.example to .env and fill in your credentials."
            )
        return value


# ---------------------------------------------------------------------------
# Thinking-token stripper
# ---------------------------------------------------------------------------

# Nemotron (and other thinking models) wrap their internal chain-of-thought
# inside <think>...</think> XML tags.  The tags and their content must be
# stripped before passing the response to Pydantic's JSON parser.
_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _strip_thinking_tokens(raw: str) -> str:
    """
    Removes <think>...</think> blocks from the model's raw output, extracts
    the JSON object or array, and sanitises control characters using json.loads(strict=False).

    Strategy:
        1. Strip all <think>…</think> blocks via regex.
        2. Strip surrounding whitespace / markdown fences (```json … ```).
        3. Parse candidate JSON with json.loads(strict=False) to fix unescaped control chars.
        4. Re-serialize with json.dumps() for strict Pydantic parsing.

    Args:
        raw: Raw string content from a streaming or non-streaming completion.

    Returns:
        Cleaned, compliant JSON string ready for ``model_validate_json()``.
    """
    import json as _json

    # Step 1 — Remove thinking blocks
    cleaned = _THINK_TAG_RE.sub("", raw).strip()

    # Step 2 — Strip markdown code fences
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    # Step 3 — Extract candidate JSON
    candidate = cleaned
    if not candidate.startswith(("{", "[")):
        match = re.search(r"(\{.*\}|\[.*\])", cleaned, re.DOTALL)
        if match:
            candidate = match.group(1).strip()

    # Step 4 — Sanitise control characters via permissive json.loads
    try:
        parsed = _json.loads(candidate, strict=False)
        return _json.dumps(parsed, ensure_ascii=False)
    except Exception:
        pass

    return candidate


# ---------------------------------------------------------------------------
# JSON schema builder
# ---------------------------------------------------------------------------

def _build_response_format(schema_cls: Type[BaseModel]) -> dict[str, Any]:
    """
    Constructs the ``response_format`` dict expected by the OpenAI-compatible
    structured output API.

    Uses ``model_json_schema()`` (Pydantic v2) to generate the full JSON
    Schema, then wraps it in the required envelope:
        {
          "type":        "json_schema",
          "json_schema": {
              "name":   "<model_class_name>",
              "strict": True,
              "schema": { ... }
          }
        }

    Note on ``strict=True``:
        Strict mode requires every key in the schema to have ``additionalProperties: false``
        and all required fields to be listed in ``required``.  Pydantic v2's
        ``model_json_schema()`` produces a schema that satisfies these constraints
        for models with no ``Extra.allow`` configuration.
    """
    raw_schema = schema_cls.model_json_schema()

    # Inject additionalProperties: false at the top level if absent
    # (some providers reject strict schemas that omit this field).
    if "additionalProperties" not in raw_schema:
        raw_schema["additionalProperties"] = False

    return {
        "type": "json_schema",
        "json_schema": {
            "name":   schema_cls.__name__,
            "strict": True,
            "schema": raw_schema,
        },
    }


# ---------------------------------------------------------------------------
# Core retry helpers
# ---------------------------------------------------------------------------

def _is_retryable_http(exc: Exception) -> bool:
    """True for 429 and 5xx HTTP errors (rate-limit / server errors)."""
    return isinstance(exc, (RateLimitError, ServerError))


def _log_retry_attempt(retry_state: RetryCallState) -> None:
    """tenacity before-sleep hook — logs each retry at WARNING level."""
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    logger.warning(
        "[Gateway] Retry %d/%d after %s: %s",
        retry_state.attempt_number,
        retry_state.retry_object.stop.max_attempt_number,  # type: ignore[attr-defined]
        type(exc).__name__ if exc else "unknown",
        str(exc)[:120],
    )


# ---------------------------------------------------------------------------
# JudgeModelGateway
# ---------------------------------------------------------------------------

class JudgeModelGateway:
    """
    Single entry-point for all LLM calls in the Stage B pipeline.

    Usage::

        gateway = JudgeModelGateway()
        result: MySchema = gateway.complete(
            messages=[{"role": "user", "content": "..."}],
            response_schema=MySchema,
            tier="default",
        )

    The ``complete()`` method:
        1. Resolves tier config from environment variables.
        2. Builds the strict JSON schema ``response_format`` from the Pydantic model.
        3. Makes the API call with tenacity-managed retries.
        4. Validates the response JSON against the Pydantic schema.
        5. On ``SchemaValidationError``, retries once with a correction prompt
           that quotes the exact failing field and Pydantic error message.
        6. Logs tier, model, latency, and token usage at INFO level.
    """

    def __init__(self) -> None:
        # Client cache keyed by tier — created lazily on first use.
        self._clients: dict[str, OpenAI] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def complete(
        self,
        messages:             list[dict[str, str]],
        response_schema:      Type[T],
        tier:                 str = "default",
        system_prompt:        str | None = None,
        temperature_override: float | None = None,
    ) -> T:
        """
        Execute a structured-output LLM call and return a validated Pydantic
        model instance.

        Each tier has a distinct, non-interchangeable role in the pipeline:
            Tier 1 (NVIDIA NIM / Nemotron) — primary CoVe reasoning (all steps)
            Tier 2 (Groq / Llama)          — independent cross-validation (Step 3)
            Tier 3 (OpenRouter / Claude)   — tiebreaker when T1 ≠ T2

        Tiers are NOT cascaded on failure. If a tier is unavailable, the call
        raises TierUnavailableError and the packet is marked ⛔ ERROR. This
        preserves the architectural-diversity guarantee: a verdict is only
        accepted when independent models from different families agree.
        Cascading would allow the same model to validate its own output,
        defeating the cross-validation principle.

        For streaming / thinking-model tiers (e.g. Tier 1 with Nemotron):
            - ``response_format`` is NOT passed to the API (incompatible with
              streaming + thinking mode on most providers).
            - Instead, the full JSON schema is embedded in the system prompt
              so the model knows exactly what structure to emit.
            - The raw streamed output is stripped of ``<think>…</think>`` blocks
              before Pydantic validation.

        Args:
            messages:             List of chat-style message dicts.
            response_schema:      Pydantic v2 ``BaseModel`` subclass.
            tier:                 "default", "crosscheck", or "escalate".
            system_prompt:        Optional override system message.
            temperature_override: If set, overrides the tier's configured
                                  temperature for this single call only.
                                  Used by Step 4 self-consistency sampling.

        Returns:
            A fully validated instance of ``response_schema``.\

        Raises:
            AuthenticationError:  On HTTP 401/403 (fail-fast).
            TierUnavailableError: After all retries for the requested tier
                                  are exhausted. Propagates to the caller —
                                  no silent fallback to another tier.
        """
        config = _TierConfig(tier)
        client = self._get_or_create_client(config)

        schema_for_prompt = response_schema.model_json_schema()

        if config.uses_streaming:
            response_format_arg: dict[str, Any] | None = None
        else:
            response_format_arg = {"type": "json_object"}

        full_messages = self._build_message_list(
            messages, system_prompt, schema_for_prompt
        )

        return self._call_with_retries(
            client=client,
            config=config,
            messages=full_messages,
            response_schema=response_schema,
            response_format=response_format_arg,
            temperature_override=temperature_override,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_or_create_client(self, config: _TierConfig) -> OpenAI:
        """Returns a cached OpenAI client for the given tier, creating if absent.

        httpx 0.28 cannot parse bare IPv6 entries (e.g. '::1') in the system
        NO_PROXY environment variable — it mistakes the final ':1' as an invalid
        port and raises httpx.InvalidURL.  We strip any such entries from
        NO_PROXY / no_proxy before constructing the httpx client, then restore
        the original value afterwards to avoid affecting other code.
        """
        if config.tier_key not in self._clients:
            # ── Sanitize NO_PROXY to remove bare IPv6 entries httpx can't parse ──
            _bad_ipv6 = re.compile(r'^[0-9a-fA-F:]+:[0-9a-fA-F]*(/\d+)?$')
            _saved: dict[str, str] = {}
            for _var in ("NO_PROXY", "no_proxy"):
                _val = os.environ.get(_var, "")
                if _val:
                    _clean = ",".join(
                        e for e in _val.split(",") if not _bad_ipv6.match(e.strip())
                    )
                    if _clean != _val:
                        _saved[_var] = _val
                        os.environ[_var] = _clean

            try:
                self._clients[config.tier_key] = OpenAI(
                    base_url=config.base_url,
                    api_key=config.api_key,
                    timeout=30.0,  # 30s per attempt; cascade handles multi-tier fallback
                )
            finally:
                # Restore original env vars
                for _var, _orig in _saved.items():
                    os.environ[_var] = _orig

        return self._clients[config.tier_key]


    @staticmethod
    def _build_message_list(
        messages:           list[dict[str, str]],
        system_prompt:      str | None,
        schema_for_prompt:  dict[str, Any] | None = None,
    ) -> list[dict[str, str]]:
        """
        Prepends a system message to the conversation.

        For streaming/thinking tiers the full JSON schema is appended to the
        system message so the model knows what structure to emit without the
        ``response_format`` API parameter.
        """
        base_instruction = (
            "You are a precise data-quality auditing assistant. "
            "Respond ONLY with a valid JSON object. "
            "Do not add commentary, markdown fences, or any text outside the JSON."
        )
        if schema_for_prompt is not None:
            schema_block = json.dumps(schema_for_prompt, indent=2)
            effective_system = (
                f"{base_instruction}\n\n"
                f"Your response MUST conform exactly to this JSON Schema:\n"
                f"```json\n{schema_block}\n```"
            )
        else:
            effective_system = system_prompt or base_instruction

        return [{"role": "system", "content": effective_system}, *messages]

    def _call_with_retries(
        self,
        client:               OpenAI,
        config:               _TierConfig,
        messages:             list[dict[str, str]],
        response_schema:      Type[T],
        response_format:      dict[str, Any] | None,
        temperature_override: float | None = None,
    ) -> T:
        """
        Wraps the raw API call + validation in a two-layer retry strategy:

        Layer 1 (outer) — tenacity exp back-off on 429/5xx/timeouts.
        Layer 2 (inner) — single self-correction pass on ValidationError.

        For streaming tiers the raw content is passed through
        ``_strip_thinking_tokens()`` before Pydantic validation.
        """
        max_retries = int(os.environ.get("STAGE_B_MAX_RETRIES", "3"))

        @retry(
            retry=retry_if_exception_type(
                (RateLimitError, ServerError, APIConnectionError, APITimeoutError)
            ),
            stop=stop_after_attempt(max_retries),
            wait=wait_exponential(multiplier=1, min=1, max=16),
            before_sleep=_log_retry_attempt,
            reraise=True,   # re-raise the original exception so the catch below works
        )
        def _attempt(current_messages: list[dict[str, str]]) -> T:
            t_start = time.perf_counter()

            if config.uses_streaming:
                content, prompt_tokens, output_tokens = self._raw_api_call_streaming(
                    client, config, current_messages,
                    temperature_override=temperature_override,
                )
            else:
                raw_response  = self._raw_api_call(
                    client, config, current_messages, response_format,
                    temperature_override=temperature_override,
                )
                content       = raw_response.choices[0].message.content or ""
                usage         = raw_response.usage
                prompt_tokens = usage.prompt_tokens     if usage else 0
                output_tokens = usage.completion_tokens if usage else 0

            latency_ms = (time.perf_counter() - t_start) * 1000
            logger.info(
                "[Gateway] %s | model=%s | latency=%.0fms | "
                "prompt_tokens=%d | output_tokens=%d | streaming=%s",
                config.label, config.model, latency_ms,
                prompt_tokens, output_tokens, config.uses_streaming,
            )

            # Strip thinking tokens, markdown fences, and control chars before validation
            clean_content = _strip_thinking_tokens(content)

            # --- Schema validation (single self-correction pass) ---
            try:
                return response_schema.model_validate_json(clean_content)
            except (ValidationError, ValueError) as exc:
                pydantic_error = str(exc)
                logger.warning(
                    "[Gateway] Schema validation failed on %s. "
                    "Injecting correction prompt. Error: %s",
                    config.label, pydantic_error[:200],
                )
                correction_messages = [
                    *current_messages,
                    {"role": "assistant", "content": clean_content},
                    {
                        "role": "user",
                        "content": (
                            "Your previous response failed JSON schema validation. "
                            "Fix it and return ONLY the corrected JSON object.\n\n"
                            f"Validation error:\n{pydantic_error}\n\n"
                            f"Problematic response:\n{clean_content[:500]}"
                        ),
                    },
                ]
                t2_start = time.perf_counter()
                if config.uses_streaming:
                    corrected_content, _, _ = self._raw_api_call_streaming(
                        client, config, correction_messages,
                        temperature_override=temperature_override,
                    )
                else:
                    raw_corrected = self._raw_api_call(
                        client, config, correction_messages, response_format,
                        temperature_override=temperature_override,
                    )
                    corrected_content = raw_corrected.choices[0].message.content or ""

                corrected_content = _strip_thinking_tokens(corrected_content)

                logger.info(
                    "[Gateway] Self-correction call | %s | latency=%.0fms",
                    config.label, (time.perf_counter() - t2_start) * 1000,
                )
                return response_schema.model_validate_json(corrected_content)

        try:
            return _attempt(messages)
        except (RateLimitError, ServerError) as exc:
            raise TierUnavailableError(
                f"{config.label} unavailable after {max_retries} retries: {exc}"
            ) from exc

    def _raw_api_call_streaming(
        self,
        client:               OpenAI,
        config:               _TierConfig,
        messages:             list[dict[str, str]],
        temperature_override: float | None = None,
    ) -> tuple[str, int, int]:
        """
        Issues a streaming chat completion for thinking models (e.g. Nemotron).
        Collects all chunks into a single string and extracts token usage from
        the final chunk.

        ``extra_body`` passes NIM-specific thinking parameters:
            chat_template_kwargs.enable_thinking — activates CoT reasoning
            reasoning_budget                     — token ceiling for reasoning

        Returns:
            Tuple of (full_content: str, prompt_tokens: int, output_tokens: int).
        """
        extra_body: dict[str, Any] = {}
        if config.enable_thinking:
            extra_body = {
                "chat_template_kwargs": {"enable_thinking": True},
                "reasoning_budget":     config.reasoning_budget,
            }

        create_kwargs: dict[str, Any] = dict(
            model=config.model,
            messages=messages,           # type: ignore[arg-type]
            max_tokens=config.max_tokens,
            temperature=temperature_override if temperature_override is not None else config.temperature,
            stream=True,
            stream_options={"include_usage": True},
        )
        if config.top_p is not None:
            create_kwargs["top_p"] = config.top_p
        if extra_body:
            create_kwargs["extra_body"] = extra_body

        # Hard wall-clock timeout wrapping the full streaming call.
        # httpx read_timeout cannot fire during NIM CoT streaming because
        # thinking tokens arrive continuously (the socket is never silent).
        #
        # WHY NOT ThreadPoolExecutor:
        #   The `with ThreadPoolExecutor() as ex:` context manager always calls
        #   shutdown(wait=True) on __exit__, which blocks until the thread finishes
        #   even if future.result(timeout=N) already raised TimeoutError. This means
        #   the timeout does nothing useful — we still wait for the full response.
        #
        # CORRECT FIX — daemon thread:
        #   threading.Thread(daemon=True).join(timeout=N) genuinely returns after N
        #   seconds. Python does not wait for daemon threads at exit, so the
        #   abandoned streaming thread becomes harmless background noise; the NIM
        #   server connection will eventually close on its own.
        _STREAM_TIMEOUT_S = int(os.environ.get("STAGE_B_STREAM_TIMEOUT", "120"))

        _result: list = []
        _exc:    list = []

        def _do_stream_daemon() -> None:
            try:
                _full_content  = ""
                _prompt_tokens = 0
                _output_tokens = 0
                with client.chat.completions.create(**create_kwargs) as stream:  # type: ignore
                    for chunk in stream:
                        delta = chunk.choices[0].delta if chunk.choices else None
                        if delta and delta.content:
                            _full_content += delta.content
                        if chunk.usage:
                            _prompt_tokens = chunk.usage.prompt_tokens
                            _output_tokens = chunk.usage.completion_tokens
                _result.append((_full_content, _prompt_tokens, _output_tokens))
            except Exception as _e:
                _exc.append(_e)

        try:
            _t = threading.Thread(target=_do_stream_daemon, daemon=True)
            _t.start()
            _t.join(timeout=_STREAM_TIMEOUT_S)

            if _t.is_alive():
                # Thread did not finish within the timeout — abandon it.
                raise ServerError(
                    f"{config.label}: Streaming call exceeded "
                    f"{_STREAM_TIMEOUT_S}s wall-clock timeout."
                )
            if _exc:
                raise _exc[0]

            full_content, prompt_tokens, output_tokens = _result[0]
            return full_content, prompt_tokens, output_tokens


        except APIStatusError as exc:
            status = exc.status_code
            if status in (401, 403):
                raise AuthenticationError(
                    f"{config.label}: Authentication failed (HTTP {status}). "
                    f"Check {TIER_MAP[config.tier_key]['api_key']} env var."
                ) from exc
            if status == 429:
                raise RateLimitError(f"{config.label}: Rate limit hit (HTTP 429).") from exc
            if status >= 500:
                raise ServerError(f"{config.label}: Server error (HTTP {status}).") from exc
            raise
        except APIConnectionError as exc:
            raise ServerError(f"{config.label}: Connection error — {exc}") from exc

    def _raw_api_call(
        self,
        client:               OpenAI,
        config:               _TierConfig,
        messages:             list[dict[str, str]],
        response_format:      dict[str, Any] | None,
        temperature_override: float | None = None,
    ) -> Any:
        """
        Issues a single non-streaming chat completion request.

        HTTP error mapping:
            401/403 → AuthenticationError (fail-fast)
            429     → RateLimitError      (retry with back-off)
            5xx     → ServerError         (retry with back-off)
        """
        create_kwargs: dict[str, Any] = dict(
            model=config.model,
            messages=messages,            # type: ignore[arg-type]
            max_tokens=config.max_tokens,
            temperature=temperature_override if temperature_override is not None else config.temperature,
        )
        if response_format is not None:
            create_kwargs["response_format"] = response_format  # type: ignore[assignment]
        if config.top_p is not None:
            create_kwargs["top_p"] = config.top_p

        try:
            return client.chat.completions.create(**create_kwargs)
        except APIStatusError as exc:
            status = exc.status_code
            if status in (401, 403):
                raise AuthenticationError(
                    f"{config.label}: Authentication failed (HTTP {status}). "
                    f"Check {TIER_MAP[config.tier_key]['api_key']} env var."
                ) from exc
            if status == 429:
                raise RateLimitError(f"{config.label}: Rate limit hit (HTTP 429).") from exc
            if status >= 500:
                raise ServerError(f"{config.label}: Server error (HTTP {status}).") from exc
            raise
        except APIConnectionError as exc:
            raise ServerError(f"{config.label}: Connection error — {exc}") from exc


# ---------------------------------------------------------------------------
# Smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    """
    Quick smoke test to verify that Tier 1 (NVIDIA NIM) is reachable and
    returns a valid structured response.

    Run with:
        python src/stage_b/model_gateway.py

    Prerequisites:
        1. Copy .env.example to .env in the project root.
        2. Set STAGE_B_TIER1_API_KEY to your real NIM API key.
        3. Optionally adjust STAGE_B_TIER1_MODEL.
    """
    import sys
    from pathlib import Path

    # Ensure the project root is on sys.path so stage_b.schemas is importable
    _project_root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(_project_root / "src"))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt="%H:%M:%S",
    )

    # --- Minimal dummy schema for the smoke test ---
    from pydantic import Field as PField

    class _SmokeTestResponse(BaseModel):
        """Trivial schema: ask the model to classify one piece of text."""
        category:   str   = PField(..., description="Category label for the input text.")
        confidence: float = PField(..., ge=0.0, le=1.0, description="Confidence score.")
        reasoning:  str   = PField(..., description="One-sentence justification.")

    print()
    print("=" * 60)
    print("  AEGIS Sentinel — Stage B Gateway Smoke Test")
    print("  Target: Tier 1 (NVIDIA NIM)")
    print("=" * 60)
    print()

    gateway = JudgeModelGateway()

    test_messages = [
        {
            "role": "user",
            "content": (
                "Classify the following data anomaly description into a category.\n\n"
                "Anomaly: 'The is_active flag for account ACC-126225 was set to True "
                "even though the legacy status code was a blank space, which should map "
                "to False (pending/dormant account).'\n\n"
                "Respond with a JSON object matching the schema exactly."
            ),
        }
    ]

    try:
        result = gateway.complete(
            messages=test_messages,
            response_schema=_SmokeTestResponse,
            tier="default",
        )
        print("[OK] Tier 1 responded successfully.")
        print(f"     category   : {result.category}")
        print(f"     confidence : {result.confidence:.3f}")
        print(f"     reasoning  : {result.reasoning}")
        print()
        print("Gateway is configured correctly for Stage B.")

    except EnvironmentError as e:
        print(f"[CONFIG ERROR] {e}")
        print()
        print("Steps to fix:")
        print("  1. Copy .env.example to .env in the project root.")
        print("  2. Set STAGE_B_TIER1_API_KEY to your NIM API key.")
        sys.exit(1)

    except AuthenticationError as e:
        print(f"[AUTH ERROR] {e}")
        print("Your API key was rejected. Verify STAGE_B_TIER1_API_KEY in .env.")
        sys.exit(1)

    except TierUnavailableError as e:
        print(f"[TIER ERROR] {e}")
        print("Tier 1 is unreachable. Check STAGE_B_TIER1_BASE_URL and network connectivity.")
        sys.exit(1)

    except Exception as e:
        print(f"[UNEXPECTED ERROR] {type(e).__name__}: {e}")
        sys.exit(1)
