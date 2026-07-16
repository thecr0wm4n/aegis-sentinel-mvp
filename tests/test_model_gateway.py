"""
tests/test_model_gateway.py
===========================
Unit tests for stage_b.model_gateway.JudgeModelGateway.

All OpenAI API calls are mocked using unittest.mock — no network calls
are made. Tests cover:
    - Thinking-token stripping (<think>…</think>)
    - Successful streaming response (via _raw_api_call_streaming mock)
    - Successful non-streaming response (via _raw_api_call mock)
    - Schema validation failure → self-correction → success
    - Schema validation failure → self-correction → second failure → raise
    - HTTP 429 retry with back-off
    - HTTP 5xx server error retry
    - HTTP 401/403 fail-fast (no retry)
    - temperature_override forwarded correctly

Strategy:
    We patch the two internal API primitives (_raw_api_call_streaming and
    _raw_api_call) and the _TierConfig constructor so tests never touch
    env vars, OpenAI clients, or real network endpoints.
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel, Field

from stage_b.model_gateway import (
    AuthenticationError,
    GatewayError,
    JudgeModelGateway,
    RateLimitError,
    ServerError,
    TierUnavailableError,
    _strip_thinking_tokens,
)

# ===========================================================================
# Tiny test schema — focused on gateway behaviour, not schema parsing
# ===========================================================================

class _Verdict(BaseModel):
    verdict: str = Field(..., description="CONFIRMED or AMBIGUOUS")
    confidence: float = Field(..., ge=0.0, le=1.0)


_VALID_JSON   = json.dumps({"verdict": "CONFIRMED", "confidence": 0.85})
_INVALID_JSON = json.dumps({"verdict": "CONFIRMED", "confidence": 9.99})  # out of range
_FIXED_JSON   = json.dumps({"verdict": "CONFIRMED", "confidence": 0.85})


# ===========================================================================
# Helpers — fake _TierConfig
# ===========================================================================

def _make_fake_config(streaming: bool = True) -> MagicMock:
    """Return a fake _TierConfig that looks like the real thing."""
    cfg = MagicMock()
    cfg.tier_key       = "default"
    cfg.label          = "Tier 1 – Test"
    cfg.model          = "test-model"
    cfg.base_url       = "https://test.example.com"
    cfg.api_key        = "test-key"
    cfg.max_tokens     = 1024
    cfg.temperature    = 1.0
    cfg.top_p          = None
    cfg.uses_streaming = streaming
    cfg.enable_thinking = False
    cfg.reasoning_budget = 1024
    return cfg


def _make_gateway_with_config(streaming: bool = True) -> tuple[JudgeModelGateway, MagicMock]:
    """
    Return a (gateway, fake_config) pair where _TierConfig always returns
    the fake config. The gateway's _get_or_create_client is also stubbed.
    """
    gw = JudgeModelGateway()
    cfg = _make_fake_config(streaming=streaming)
    return gw, cfg


# ===========================================================================
# _strip_thinking_tokens
# ===========================================================================

class TestStripThinkingTokens:
    def test_strips_single_think_block(self):
        raw = "<think>internal reasoning here</think>result"
        assert _strip_thinking_tokens(raw) == "result"

    def test_strips_multiline_think_block(self):
        raw = '<think>\nline1\nline2\n</think>{"key": "value"}'
        assert _strip_thinking_tokens(raw) == '{"key": "value"}'

    def test_strips_case_insensitive(self):
        raw = "<THINK>uppercase</THINK>result"
        assert _strip_thinking_tokens(raw) == "result"

    def test_no_think_block_unchanged(self):
        raw = '{"verdict": "CONFIRMED"}'
        assert _strip_thinking_tokens(raw) == raw

    def test_empty_think_block(self):
        raw = "<think></think>clean"
        assert _strip_thinking_tokens(raw) == "clean"

    def test_multiple_think_blocks_all_stripped(self):
        raw = "<think>first</think>middle<think>second</think>end"
        assert _strip_thinking_tokens(raw) == "middleend"


# ===========================================================================
# Streaming path (Tier 1)
# ===========================================================================

class TestStreamingPath:
    """Tests for uses_streaming=True code path."""

    def _run(self, gw: JudgeModelGateway, cfg: MagicMock,
             content: str, temperature_override: float | None = None):
        """
        Calls gateway.complete() with _TierConfig and _raw_api_call_streaming
        both patched. Returns (result, mock_stream).
        """
        with (
            patch("stage_b.model_gateway._TierConfig", return_value=cfg),
            patch.object(gw, "_get_or_create_client", return_value=MagicMock()),
            patch.object(gw, "_raw_api_call_streaming", return_value=(content, 100, 50))
              as mock_stream,
        ):
            result = gw.complete(
                messages=[{"role": "user", "content": "test"}],
                response_schema=_Verdict,
                temperature_override=temperature_override,
            )
        return result, mock_stream

    def test_valid_streaming_response_returns_schema(self):
        gw, cfg = _make_gateway_with_config(streaming=True)
        result, _ = self._run(gw, cfg, _VALID_JSON)
        assert isinstance(result, _Verdict)
        assert result.verdict == "CONFIRMED"
        assert result.confidence == pytest.approx(0.85)

    def test_thinking_tokens_stripped_before_validation(self):
        gw, cfg = _make_gateway_with_config(streaming=True)
        content_with_think = f"<think>scratch work…</think>{_VALID_JSON}"
        result, _ = self._run(gw, cfg, content_with_think)
        assert isinstance(result, _Verdict)
        assert result.confidence == pytest.approx(0.85)

    def test_temperature_override_forwarded_to_streaming_call(self):
        gw, cfg = _make_gateway_with_config(streaming=True)
        result, mock_stream = self._run(gw, cfg, _VALID_JSON, temperature_override=0.3)
        _, kwargs = mock_stream.call_args
        assert kwargs.get("temperature_override") == pytest.approx(0.3)

    def test_none_temperature_override_forwarded_as_none(self):
        gw, cfg = _make_gateway_with_config(streaming=True)
        result, mock_stream = self._run(gw, cfg, _VALID_JSON, temperature_override=None)
        _, kwargs = mock_stream.call_args
        assert kwargs.get("temperature_override") is None


# ===========================================================================
# Non-streaming path (Tiers 2 & 3)
# ===========================================================================

class TestNonStreamingPath:
    """Tests for uses_streaming=False code path (Groq / OpenRouter)."""

    def _make_non_streaming_response(self, content: str) -> MagicMock:
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = content
        resp.usage.prompt_tokens = 100
        resp.usage.completion_tokens = 50
        return resp

    def _run(self, gw: JudgeModelGateway, cfg: MagicMock,
             content: str, temperature_override: float | None = None):
        raw_resp = self._make_non_streaming_response(content)
        with (
            patch("stage_b.model_gateway._TierConfig", return_value=cfg),
            patch.object(gw, "_get_or_create_client", return_value=MagicMock()),
            patch.object(gw, "_raw_api_call", return_value=raw_resp) as mock_call,
        ):
            result = gw.complete(
                messages=[{"role": "user", "content": "test"}],
                response_schema=_Verdict,
                temperature_override=temperature_override,
            )
        return result, mock_call

    def test_valid_non_streaming_response_returns_schema(self):
        gw, cfg = _make_gateway_with_config(streaming=False)
        result, _ = self._run(gw, cfg, _VALID_JSON)
        assert isinstance(result, _Verdict)
        assert result.confidence == pytest.approx(0.85)

    def test_temperature_override_forwarded_to_raw_call(self):
        gw, cfg = _make_gateway_with_config(streaming=False)
        result, mock_call = self._run(gw, cfg, _VALID_JSON, temperature_override=0.2)
        _, kwargs = mock_call.call_args
        assert kwargs.get("temperature_override") == pytest.approx(0.2)

    def test_response_format_json_object_is_passed(self):
        """Verify that non-streaming path passes response_format={'type':'json_object'}.

        _raw_api_call signature: (self, client, config, messages, response_format, ...)
        response_format is the 4th positional arg (index 3 in args).
        """
        gw, cfg = _make_gateway_with_config(streaming=False)
        raw_resp = self._make_non_streaming_response(_VALID_JSON)
        captured: list = []  # will hold (args, kwargs)

        def _capture(*args, **kwargs):
            captured.append((args, kwargs))
            return raw_resp

        with (
            patch("stage_b.model_gateway._TierConfig", return_value=cfg),
            patch.object(gw, "_get_or_create_client", return_value=MagicMock()),
            patch.object(gw, "_raw_api_call", side_effect=_capture),
        ):
            gw.complete(
                messages=[{"role": "user", "content": "test"}],
                response_schema=_Verdict,
            )

        assert captured, "Expected _raw_api_call to have been called"
        call_args, call_kwargs = captured[0]
        # response_format may arrive as positional arg[3] or keyword
        rf = call_kwargs.get("response_format") or (call_args[3] if len(call_args) > 3 else None)
        assert rf == {"type": "json_object"}


# ===========================================================================
# Self-correction
# ===========================================================================

class TestSelfCorrection:
    """Tests the single self-correction pass on schema validation failure."""

    def test_self_correction_fires_and_succeeds(self):
        """First streaming call returns invalid JSON, correction returns valid."""
        gw, cfg = _make_gateway_with_config(streaming=True)
        call_count = 0

        def _side(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return (_INVALID_JSON if call_count == 1 else _FIXED_JSON), 100, 50

        with (
            patch("stage_b.model_gateway._TierConfig", return_value=cfg),
            patch.object(gw, "_get_or_create_client", return_value=MagicMock()),
            patch.object(gw, "_raw_api_call_streaming", side_effect=_side),
        ):
            result = gw.complete(
                messages=[{"role": "user", "content": "test"}],
                response_schema=_Verdict,
            )

        assert isinstance(result, _Verdict)
        assert call_count == 2  # 1 original + 1 correction

    def test_double_failure_raises(self):
        """Both original and correction return invalid JSON → exception raised."""
        gw, cfg = _make_gateway_with_config(streaming=True)

        with (
            patch("stage_b.model_gateway._TierConfig", return_value=cfg),
            patch.object(gw, "_get_or_create_client", return_value=MagicMock()),
            patch.object(gw, "_raw_api_call_streaming", return_value=(_INVALID_JSON, 100, 50)),
        ):
            with pytest.raises(Exception):  # ValidationError or ValueError
                gw.complete(
                    messages=[{"role": "user", "content": "test"}],
                    response_schema=_Verdict,
                )


# ===========================================================================
# Retry policy
# ===========================================================================

class TestRetryPolicy:
    """
    Tests that rate-limit / server errors are retried, and auth errors
    are fail-fast.

    We patch _call_with_retries' inner worker (_raw_api_call_streaming)
    so tenacity sees the exceptions and exercises its retry logic. We also
    mock tenacity's sleep so tests run instantly.
    """

    def _setup(self, streaming=True):
        gw, cfg = _make_gateway_with_config(streaming=streaming)
        return gw, cfg

    def test_rate_limit_retried_then_succeeds(self, mocker):
        gw, cfg = self._setup()
        call_count = 0
        mocker.patch("tenacity.nap.sleep")

        def _side(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise RateLimitError("429")
            return _VALID_JSON, 100, 50

        with (
            patch("stage_b.model_gateway._TierConfig", return_value=cfg),
            patch.object(gw, "_get_or_create_client", return_value=MagicMock()),
            patch.object(gw, "_raw_api_call_streaming", side_effect=_side),
        ):
            result = gw.complete(
                messages=[{"role": "user", "content": "test"}],
                response_schema=_Verdict,
            )

        assert isinstance(result, _Verdict)
        assert call_count == 2

    def test_persistent_rate_limit_raises_tier_unavailable(self, mocker):
        """429 on every attempt → tenacity exhausts retries and raises RetryError."""
        import tenacity
        gw, cfg = self._setup()
        mocker.patch("tenacity.nap.sleep")

        with (
            patch("stage_b.model_gateway._TierConfig", return_value=cfg),
            patch.object(gw, "_get_or_create_client", return_value=MagicMock()),
            patch.object(gw, "_raw_api_call_streaming",
                         side_effect=RateLimitError("429")),
        ):
            with pytest.raises((TierUnavailableError, tenacity.RetryError)):
                gw.complete(
                    messages=[{"role": "user", "content": "test"}],
                    response_schema=_Verdict,
                )

    def test_auth_error_is_not_retried(self, mocker):
        """401/403 → AuthenticationError raised immediately — call_count must be 1."""
        gw, cfg = self._setup()
        mocker.patch("tenacity.nap.sleep")
        call_count = 0

        def _side(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            raise AuthenticationError("Bad key")

        with (
            patch("stage_b.model_gateway._TierConfig", return_value=cfg),
            patch.object(gw, "_get_or_create_client", return_value=MagicMock()),
            patch.object(gw, "_raw_api_call_streaming", side_effect=_side),
        ):
            with pytest.raises(AuthenticationError):
                gw.complete(
                    messages=[{"role": "user", "content": "test"}],
                    response_schema=_Verdict,
                )

        # Must not be retried
        assert call_count == 1

    def test_server_error_retried_then_succeeds(self, mocker):
        """5xx → ServerError is retried; succeeds on second attempt."""
        gw, cfg = self._setup()
        mocker.patch("tenacity.nap.sleep")
        call_count = 0

        def _side(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ServerError("503")
            return _VALID_JSON, 100, 50

        with (
            patch("stage_b.model_gateway._TierConfig", return_value=cfg),
            patch.object(gw, "_get_or_create_client", return_value=MagicMock()),
            patch.object(gw, "_raw_api_call_streaming", side_effect=_side),
        ):
            result = gw.complete(
                messages=[{"role": "user", "content": "test"}],
                response_schema=_Verdict,
            )

        assert isinstance(result, _Verdict)
        assert call_count == 2
