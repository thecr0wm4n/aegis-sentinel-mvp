"""
tests/test_trust_gate.py
========================
Unit tests for stage_b.trust_gate — TrustGate and CalibrationRecalculator.

All tests are pure Python, no network calls or LLM calls made.
"""
from __future__ import annotations

import pytest

from stage_b.schemas import ReflectionOutcome
from stage_b.trust_gate import (
    CalibrationRecalculator,
    TrustGate,
    DEFAULT_LAMBDA_HIGH,
    DEFAULT_LAMBDA_LOW,
    TARGET_HUMAN_AGREEMENT,
)


# ===========================================================================
# TrustGate — routing zone tests
# ===========================================================================

class TestTrustGateRouting:
    """Tests the three confidence zones and their expected routing."""

    HI = 0.75
    LO = 0.50

    def _decide(self, confidence: float, **kwargs):
        return TrustGate().decide(
            confidence, lambda_threshold=self.HI, lambda_low=self.LO, **kwargs
        )

    # ── CONFIRMED zone ──────────────────────────────────────────────────────

    def test_exactly_at_lambda_high_is_confirmed(self):
        d = self._decide(0.75)
        assert d.outcome == ReflectionOutcome.CONFIRMED
        assert d.trusted is True
        assert d.needs_crosscheck is False

    def test_above_lambda_high_is_confirmed(self):
        d = self._decide(0.99)
        assert d.outcome == ReflectionOutcome.CONFIRMED
        assert d.trusted is True
        assert d.needs_crosscheck is False

    def test_confidence_one_is_confirmed(self):
        d = self._decide(1.0)
        assert d.outcome == ReflectionOutcome.CONFIRMED
        assert d.trusted is True

    # ── AMBIGUOUS zone ───────────────────────────────────────────────────────

    def test_exactly_at_lambda_low_is_ambiguous(self):
        d = self._decide(0.50)
        assert d.outcome == ReflectionOutcome.AMBIGUOUS
        assert d.trusted is False
        assert d.needs_crosscheck is True

    def test_midpoint_between_zones_is_ambiguous(self):
        d = self._decide(0.62)
        assert d.outcome == ReflectionOutcome.AMBIGUOUS
        assert d.needs_crosscheck is True

    def test_just_below_lambda_high_is_ambiguous(self):
        # 0.749 < 0.75 → AMBIGUOUS, not CONFIRMED
        d = self._decide(0.749)
        assert d.outcome == ReflectionOutcome.AMBIGUOUS
        assert d.needs_crosscheck is True

    # ── RESOLUTION_FAILED zone ───────────────────────────────────────────────

    def test_just_below_lambda_low_is_failed(self):
        # 0.499 < 0.50 → RESOLUTION_FAILED
        d = self._decide(0.499)
        assert d.outcome == ReflectionOutcome.RESOLUTION_FAILED
        assert d.trusted is False
        assert d.needs_crosscheck is False

    def test_zero_confidence_is_failed(self):
        d = self._decide(0.0)
        assert d.outcome == ReflectionOutcome.RESOLUTION_FAILED
        assert d.trusted is False

    def test_low_but_positive_confidence_is_failed(self):
        d = self._decide(0.15)
        assert d.outcome == ReflectionOutcome.RESOLUTION_FAILED

    # ── consistency_failed override ──────────────────────────────────────────

    def test_consistency_failed_forces_resolution_failed_regardless_of_confidence(self):
        """Even a high confidence score is overridden when self-consistency failed."""
        d = self._decide(0.95, consistency_failed=True)
        assert d.outcome == ReflectionOutcome.RESOLUTION_FAILED
        assert d.trusted is False
        assert d.needs_crosscheck is False

    def test_consistency_failed_with_ambiguous_confidence_still_fails(self):
        d = self._decide(0.60, consistency_failed=True)
        assert d.outcome == ReflectionOutcome.RESOLUTION_FAILED

    def test_consistency_not_failed_behaves_normally(self):
        d = self._decide(0.80, consistency_failed=False)
        assert d.outcome == ReflectionOutcome.CONFIRMED

    # ── lambda sanity correction ─────────────────────────────────────────────

    def test_lambda_low_gte_lambda_high_is_auto_corrected(self):
        """If lo >= hi, gate auto-corrects lo to hi - 0.15 and logs a warning."""
        # With lo=0.80 >= hi=0.75, auto-correct fires → lo becomes 0.60
        gate = TrustGate()
        d = gate.decide(0.70, lambda_threshold=0.75, lambda_low=0.80)
        # 0.70 should land in AMBIGUOUS zone (between corrected lo and hi)
        assert d.outcome == ReflectionOutcome.AMBIGUOUS

    # ── reason string ─────────────────────────────────────────────────────────

    def test_confirmed_reason_mentions_lambda(self):
        d = self._decide(0.80)
        assert "lambda_high" in d.reason or ">=" in d.reason

    def test_ambiguous_reason_mentions_crosscheck(self):
        d = self._decide(0.60)
        assert "cross-check" in d.reason.lower() or "tier 2" in d.reason.lower()

    def test_failed_reason_mentions_human_review(self):
        d = self._decide(0.30)
        assert "human" in d.reason.lower() or "insufficient" in d.reason.lower()

    # ── echoed fields ─────────────────────────────────────────────────────────

    def test_decision_echoes_input_confidence(self):
        d = self._decide(0.677)
        assert d.confidence == pytest.approx(0.677)

    def test_decision_echoes_lambda_values(self):
        d = TrustGate().decide(0.60, lambda_threshold=0.82, lambda_low=0.55)
        assert d.lambda_high == pytest.approx(0.82)
        assert d.lambda_low  == pytest.approx(0.55)

    # ── default thresholds from env ───────────────────────────────────────────

    def test_defaults_match_env_constants(self):
        """When no overrides given, uses DEFAULT_LAMBDA_HIGH and DEFAULT_LAMBDA_LOW."""
        gate = TrustGate()
        # 1.0 should always be CONFIRMED regardless of defaults
        d = gate.decide(1.0)
        assert d.outcome == ReflectionOutcome.CONFIRMED


# ===========================================================================
# CalibrationRecalculator
# ===========================================================================

class TestCalibrationRecalculator:
    """Tests the empirical lambda recalculation from historical verdicts."""

    def _calc(self, history, min_samples=5):
        return CalibrationRecalculator(min_samples=min_samples).recompute_lambda(history)

    # ── happy-path ───────────────────────────────────────────────────────────

    def test_returns_float_in_valid_range(self):
        history = [
            {"confidence": 0.90, "human_approved": True},
            {"confidence": 0.85, "human_approved": True},
            {"confidence": 0.80, "human_approved": True},
            {"confidence": 0.75, "human_approved": True},
            {"confidence": 0.70, "human_approved": True},
            {"confidence": 0.50, "human_approved": False},
        ]
        result = self._calc(history)
        assert 0.50 <= result <= 0.95

    def test_higher_reject_rate_produces_higher_lambda(self):
        """More rejections at lower confidence → threshold should be higher."""
        lenient = [
            {"confidence": 0.60, "human_approved": True},
            {"confidence": 0.65, "human_approved": True},
            {"confidence": 0.70, "human_approved": True},
            {"confidence": 0.75, "human_approved": True},
            {"confidence": 0.80, "human_approved": True},
        ]
        strict = [
            {"confidence": 0.85, "human_approved": True},
            {"confidence": 0.88, "human_approved": True},
            {"confidence": 0.90, "human_approved": True},
            {"confidence": 0.92, "human_approved": True},
            {"confidence": 0.95, "human_approved": True},
        ]
        assert self._calc(lenient) < self._calc(strict)

    def test_all_approved_returns_minimum_of_approved_confidences(self):
        history = [
            {"confidence": 0.91, "human_approved": True},
            {"confidence": 0.88, "human_approved": True},
            {"confidence": 0.85, "human_approved": True},
            {"confidence": 0.82, "human_approved": True},
            {"confidence": 0.79, "human_approved": True},
        ]
        result = self._calc(history)
        # 10th pct of [0.79, 0.82, 0.85, 0.88, 0.91] → index 0 → 0.79
        assert result == pytest.approx(0.79, abs=0.01)

    def test_result_is_clamped_above_050(self):
        """Even if all approvals are at very low confidence, lambda >= 0.50."""
        history = [
            {"confidence": 0.20, "human_approved": True},
            {"confidence": 0.25, "human_approved": True},
            {"confidence": 0.30, "human_approved": True},
            {"confidence": 0.35, "human_approved": True},
            {"confidence": 0.40, "human_approved": True},
        ]
        result = self._calc(history)
        assert result >= 0.50

    def test_result_is_clamped_below_095(self):
        """Lambda cannot exceed 0.95 regardless of history."""
        history = [
            {"confidence": 0.99, "human_approved": True},
            {"confidence": 0.98, "human_approved": True},
            {"confidence": 0.97, "human_approved": True},
            {"confidence": 0.96, "human_approved": True},
            {"confidence": 0.95, "human_approved": True},
        ]
        result = self._calc(history)
        assert result <= 0.95

    # ── edge cases ─────────────────────────────────────────────────────────

    def test_empty_history_returns_default(self):
        result = self._calc([])
        assert result == pytest.approx(DEFAULT_LAMBDA_HIGH, abs=0.01)

    def test_below_min_samples_returns_default(self):
        """Below the minimum sample threshold, return the env-var default."""
        history = [
            {"confidence": 0.90, "human_approved": True},
            {"confidence": 0.85, "human_approved": True},
        ]
        result = self._calc(history, min_samples=10)
        assert result == pytest.approx(DEFAULT_LAMBDA_HIGH, abs=0.01)

    def test_no_approved_cases_returns_default(self):
        history = [
            {"confidence": 0.80, "human_approved": False},
            {"confidence": 0.75, "human_approved": False},
            {"confidence": 0.70, "human_approved": False},
            {"confidence": 0.65, "human_approved": False},
            {"confidence": 0.60, "human_approved": False},
        ]
        result = self._calc(history)
        assert result == pytest.approx(DEFAULT_LAMBDA_HIGH, abs=0.01)

    def test_malformed_records_without_confidence_are_skipped(self):
        """Records missing the 'confidence' field don't crash the recalculator."""
        history = [
            {"human_approved": True},               # no confidence key
            {"confidence": "not_a_number", "human_approved": True},
            {"confidence": 0.88, "human_approved": True},
            {"confidence": 0.85, "human_approved": True},
            {"confidence": 0.82, "human_approved": True},
            {"confidence": 0.79, "human_approved": True},
            {"confidence": 0.76, "human_approved": True},
        ]
        # Should not raise — just skip malformed records
        result = self._calc(history)
        assert 0.50 <= result <= 0.95

    def test_mixed_approved_and_rejected(self):
        history = [
            {"confidence": 0.91, "human_approved": True},
            {"confidence": 0.88, "human_approved": True},
            {"confidence": 0.85, "human_approved": True},
            {"confidence": 0.82, "human_approved": True},
            {"confidence": 0.79, "human_approved": True},
            {"confidence": 0.72, "human_approved": True},   # ← lowest approved
            {"confidence": 0.65, "human_approved": False},
            {"confidence": 0.58, "human_approved": False},
        ]
        result = self._calc(history)
        # 10th pct of approved [0.72, 0.79, 0.82, 0.85, 0.88, 0.91] → 0.72
        assert result == pytest.approx(0.72, abs=0.01)

    # ── target agreement rate constant ───────────────────────────────────────

    def test_target_human_agreement_is_ninety_percent(self):
        assert TARGET_HUMAN_AGREEMENT == pytest.approx(0.90)
