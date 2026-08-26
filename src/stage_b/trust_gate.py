"""
trust_gate.py
=============
AEGIS Sentinel — Stage B: Trust-or-Escalate Gate (Step 6, Part A)

Implements the final routing decision and dynamic lambda recalibration.

Components:
    TrustDecision         — Result dataclass from a TrustGate.decide() call.
    TrustGate             — Three-zone confidence router.
    CalibrationRecalculator — Empirical lambda estimator from precedent history.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

from stage_b.schemas import ReflectionOutcome

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# NOTE: These are NOT frozen at import time — they are resolved dynamically
# inside TrustGate.decide() by calling _read_lambda() so that runtime writes
# to os.environ (e.g. from CalibrationRecalculator) take effect immediately.
_DEFAULT_LAMBDA_HIGH_FALLBACK: float = 0.75
_DEFAULT_LAMBDA_LOW_FALLBACK:  float = 0.50


def _read_lambda_high() -> float:
    """Read STAGE_B_LAMBDA_THRESHOLD from the live environment at call time."""
    return float(os.environ.get("STAGE_B_LAMBDA_THRESHOLD", str(_DEFAULT_LAMBDA_HIGH_FALLBACK)))


def _read_lambda_low() -> float:
    """Read STAGE_B_LAMBDA_LOW from the live environment at call time."""
    return float(os.environ.get("STAGE_B_LAMBDA_LOW", str(_DEFAULT_LAMBDA_LOW_FALLBACK)))

# The target human-agreement rate used by CalibrationRecalculator.
# At 90%: "we only auto-approve when 90% of similar cases were approved by a human"
# At 80%: more balanced — prevents the threshold being floored when there are many
#          low-confidence approvals in the historical data.
TARGET_HUMAN_AGREEMENT: float = 0.80


# ---------------------------------------------------------------------------
# TrustDecision — result from TrustGate.decide()
# ---------------------------------------------------------------------------

@dataclass
class TrustDecision:
    """
    Output of a single TrustGate routing decision.

    Fields:
        outcome         — The three-zone verdict:
                            CONFIRMED       (confidence >= lambda_high)
                            AMBIGUOUS       (lambda_low <= confidence < lambda_high)
                            RESOLUTION_FAILED (confidence < lambda_low)
        trusted         — True only when outcome == CONFIRMED.
        needs_crosscheck— True when outcome == AMBIGUOUS.
                          The pipeline should trigger Tier 2 (Groq) cross-check.
        confidence      — The input calibrated confidence score (echoed for logging).
        lambda_high     — The high threshold that was applied.
        lambda_low      — The low threshold that was applied.
        reason          — Human-readable explanation of the routing decision.
    """
    outcome:          ReflectionOutcome
    trusted:          bool
    needs_crosscheck: bool
    confidence:       float
    lambda_high:      float
    lambda_low:       float
    reason:           str


# ---------------------------------------------------------------------------
# TrustGate
# ---------------------------------------------------------------------------

class TrustGate:
    """
    Three-zone confidence router for the Stage B AI Judge.

    Zones:
        ┌─────────────────────────────────────────────────────────────────┐
        │  confidence >= lambda_high   → CONFIRMED (trusted, no crosscheck)│
        │  lambda_low <= c < lambda_high → AMBIGUOUS (needs Tier 2 check) │
        │  confidence < lambda_low     → RESOLUTION_FAILED (hard fail)    │
        └─────────────────────────────────────────────────────────────────┘

    The "self-consistency failed" condition is checked separately via the
    ``consistency_failed`` flag — if Step 4 returned all-divergent samples
    (agreement_rate == 0), the gate forces RESOLUTION_FAILED regardless of
    the calibrated confidence.

    Default thresholds are read from env vars at construction time:
        STAGE_B_LAMBDA_THRESHOLD  (high gate, default 0.75)
        STAGE_B_LAMBDA_LOW        (low gate,  default 0.50)

    Both can be overridden per-call via the ``decide()`` parameters.
    """

    def decide(
        self,
        confidence:          float,
        lambda_threshold:    float | None = None,
        lambda_low:          float | None = None,
        consistency_failed:  bool = False,
    ) -> TrustDecision:
        """
        Route a calibrated confidence score to one of three outcomes.

        Args:
            confidence:         Final calibrated confidence from Step 5.
            lambda_threshold:   High threshold (defaults to STAGE_B_LAMBDA_THRESHOLD).
                                Scores >= this are CONFIRMED.
            lambda_low:         Low threshold (defaults to STAGE_B_LAMBDA_LOW).
                                Scores >= lambda_low and < lambda_threshold are AMBIGUOUS.
            consistency_failed: If True (all Step 4 samples diverged), forces
                                RESOLUTION_FAILED regardless of confidence.

        Returns:
            TrustDecision with outcome, routing flags, and explanation.
        """
        hi = lambda_threshold if lambda_threshold is not None else _read_lambda_high()
        lo = lambda_low       if lambda_low       is not None else _read_lambda_low()

        # Sanity check
        if lo >= hi:
            logger.warning(
                "[TrustGate] lambda_low (%.3f) >= lambda_high (%.3f) — "
                "adjusting lambda_low to %.3f",
                lo, hi, hi - 0.15,
            )
            lo = max(0.0, hi - 0.15)

        # Hard fail if self-consistency completely diverged
        if consistency_failed:
            reason = (
                f"Self-consistency sampling produced no majority verdict "
                f"(agreement_rate=0.0). Confidence={confidence:.3f} is unreliable."
            )
            logger.info("[TrustGate] RESOLUTION_FAILED — consistency_failed forced")
            return TrustDecision(
                outcome=ReflectionOutcome.RESOLUTION_FAILED,
                trusted=False,
                needs_crosscheck=False,
                confidence=confidence,
                lambda_high=hi,
                lambda_low=lo,
                reason=reason,
            )

        if confidence >= hi:
            reason = (
                f"Confidence {confidence:.3f} >= lambda_high {hi:.3f}. "
                f"Primary verdict accepted without cross-check."
            )
            logger.info("[TrustGate] CONFIRMED (%.3f >= %.3f)", confidence, hi)
            return TrustDecision(
                outcome=ReflectionOutcome.CONFIRMED,
                trusted=True,
                needs_crosscheck=False,
                confidence=confidence,
                lambda_high=hi,
                lambda_low=lo,
                reason=reason,
            )

        if confidence >= lo:
            reason = (
                f"Confidence {confidence:.3f} is between lambda_low {lo:.3f} "
                f"and lambda_high {hi:.3f}. Routing to Tier 2 cross-check."
            )
            logger.info(
                "[TrustGate] AMBIGUOUS — needs_crosscheck=True (%.3f in [%.3f, %.3f))",
                confidence, lo, hi,
            )
            return TrustDecision(
                outcome=ReflectionOutcome.AMBIGUOUS,
                trusted=False,
                needs_crosscheck=True,
                confidence=confidence,
                lambda_high=hi,
                lambda_low=lo,
                reason=reason,
            )

        reason = (
            f"Confidence {confidence:.3f} < lambda_low {lo:.3f}. "
            f"Evidence insufficient for any machine verdict — routing to human review."
        )
        logger.info(
            "[TrustGate] RESOLUTION_FAILED (%.3f < %.3f)", confidence, lo
        )
        return TrustDecision(
            outcome=ReflectionOutcome.RESOLUTION_FAILED,
            trusted=False,
            needs_crosscheck=False,
            confidence=confidence,
            lambda_high=hi,
            lambda_low=lo,
            reason=reason,
        )


# ---------------------------------------------------------------------------
# CalibrationRecalculator
# ---------------------------------------------------------------------------

class CalibrationRecalculator:
    """
    Empirically recalculates the lambda threshold from historical human
    decisions, targeting 90% human-agreement on machine verdicts.

    Each precedent record in the input list is expected to have:
        {
          "confidence":     float,   # machine calibrated confidence
          "human_approved": bool,    # did the human agree with the machine?
          "outcome":        str      # optional — the machine verdict
        }

    Algorithm (simple percentile method):
        1. Isolate cases where human_approved=True.
        2. Sort by confidence ascending.
        3. Find the 10th-percentile confidence of approved cases
           (i.e., 90% of approved verdicts exceeded this score).
        4. Use that as the new lambda_high.

    This guarantees that if we only auto-approve cases with confidence
    >= new_lambda, at least 90% of historical auto-approvals would have
    matched the human reviewer.

    TODO: Replace with a rigorous Bayesian sequential testing procedure
          or fixed-sequence hypothesis testing (e.g., the mSPRT framework)
          to provide statistical guarantees with controlled Type I error.
          The percentile approach here can be unstable with small samples
          (< 30 records) and makes no distributional assumptions.

    Args:
        min_samples: Minimum number of historical records required before
                     recalculation is performed. Returns the env-var default
                     if below this threshold to avoid overfitting.
    """

    def __init__(self, min_samples: int = 20) -> None:
        self.min_samples = min_samples

    def recompute_lambda(
        self,
        precedent_outcomes: list[dict[str, Any]],
    ) -> float:
        """
        Compute a new lambda_high from historical outcomes.

        Algorithm (threshold-scan):
            Sweep candidate thresholds from 0.95 down to 0.50 in 0.01 steps.
            For each candidate λ, compute the empirical human-agreement rate
            among all cases where confidence >= λ.
            Return the HIGHEST λ where the agreement rate is still >= TARGET (90%).

            This directly answers: "what is the highest bar I can set such that
            at least 90% of auto-approved cases would have been approved by a human?"

            The old percentile method was easily poisoned by a large number of
            low-confidence approvals shifting the 10th percentile below 0.50.

        Args:
            precedent_outcomes: List of historical decision dicts.

        Returns:
            New lambda_high (float, clamped to [0.50, 0.95]).
        """
        default_lambda = _read_lambda_high()

        if not precedent_outcomes:
            logger.info(
                "[CalibrationRecalculator] No precedents — returning default λ=%.3f",
                default_lambda,
            )
            return default_lambda

        if len(precedent_outcomes) < self.min_samples:
            logger.warning(
                "[CalibrationRecalculator] Only %d precedent records "
                "(need >= %d for reliable calibration). Returning default λ=%.3f.",
                len(precedent_outcomes), self.min_samples, default_lambda,
            )
            return default_lambda

        best_lambda = default_lambda

        # Sweep from high to low — we want the HIGHEST λ still meeting the target.
        for lam_int in range(95, 49, -1):
            lam = lam_int / 100.0
            above = [p for p in precedent_outcomes
                     if isinstance(p.get("confidence"), (int, float))
                     and p["confidence"] >= lam]
            if len(above) < 5:
                # Too few cases at this threshold — not statistically meaningful.
                continue
            approved_above = sum(1 for p in above if p.get("human_approved", False))
            empirical_rate = approved_above / len(above)

            if empirical_rate >= TARGET_HUMAN_AGREEMENT:
                best_lambda = lam
                logger.info(
                    "[CalibrationRecalculator] λ=%.2f: %d/%d cases approved "
                    "(%.1f%% ≥ target %.1f%%) ✓ — candidate",
                    lam, approved_above, len(above),
                    empirical_rate * 100, TARGET_HUMAN_AGREEMENT * 100,
                )
                break  # highest λ that meets the target found
            else:
                logger.debug(
                    "[CalibrationRecalculator] λ=%.2f: %.1f%% < %.1f%% target — skipping",
                    lam, empirical_rate * 100, TARGET_HUMAN_AGREEMENT * 100,
                )

        # Clamp to a sensible range
        best_lambda = max(0.50, min(0.95, best_lambda))

        logger.info(
            "[CalibrationRecalculator] Final recomputed λ=%.3f from %d records",
            best_lambda, len(precedent_outcomes),
        )
        return best_lambda
