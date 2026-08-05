"""
schemas.py
==========
AEGIS Sentinel — Stage B: Typed Data Contracts (Pydantic v2)

This module defines the complete, validated data model for the Stage B AI Judge
pipeline. Every model maps precisely to either:

  A) The output produced by Stage A (gatekeeper.py) — EvidencePacket and
     its nested sub-models — ensuring zero data loss or shape mismatch when
     deserialising escalation_queue.json.

  B) The intermediate and final outputs of the 6-step CoVe pipeline — ensuring
     every LLM response is structurally validated before being acted upon.

Schema ownership map:
  Stage A output  →  EvidencePacket
                       ├── AnomalyDetail
                       ├── SuspectNode
                       │    ├── NodeMetadata
                       │    │    ├── BusinessContext
                       │    │    ├── GovernanceTags
                       │    │    └── RoutingTripwires
                       │    └── SandboxResult       (from gatekeeper_enrichment)
                       └── GatekeeperEnrichment

  CoVe Step 1    ->  HypothesisDraft
  CoVe Step 2    ->  VerificationQA
  CoVe Step 3    ->  VerificationQA      (reused for blind answers)
  CoVe Step 4a   ->  SelfConsistencySample   (legacy mode)
  CoVe Step 4b   ->  DebateStatement * 3 + PDJDebateRecord  (PDJ mode)
  CoVe Step 5    ->  CalibratedConfidence
  CoVe Step 6    ->  (gate logic; no model needed)
  Final output   ->  StageBVerdict
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


# ===========================================================================
# Enumerations
# ===========================================================================

class DataSensitivity(str, Enum):
    HIGH   = "HIGH"
    MEDIUM = "MEDIUM"
    LOW    = "LOW"


class RegulatoryScope(str, Enum):
    SOX_COMPLIANT = "SOX_COMPLIANT"
    GDPR          = "GDPR"
    INTERNAL      = "INTERNAL"
    NONE          = "NONE"


class UnrecognizedValueAction(str, Enum):
    FAIL            = "FAIL"
    ROUTE_TO_STAGE_B = "ROUTE_TO_STAGE_B"
    ALLOW           = "ALLOW"


class GatekeeperRouting(str, Enum):
    STAGE_B              = "STAGE_B"
    FAST_TRACK           = "FAST_TRACK"
    MANUAL_INVESTIGATION = "MANUAL_INVESTIGATION"


class ReflectionOutcome(str, Enum):
    CONFIRMED         = "CONFIRMED"
    AMBIGUOUS         = "AMBIGUOUS"
    RESOLUTION_FAILED = "RESOLUTION_FAILED"


class DebateRole(str, Enum):
    """Identifies the speaker in a Prosecutor / Defender / Judge debate (Step 4 PDJ mode)."""
    PROSECUTOR = "PROSECUTOR"   # argues the hypothesis IS correct
    DEFENDER   = "DEFENDER"     # argues the hypothesis is WRONG or overstated
    JUDGE      = "JUDGE"        # arbitrates after reading both arguments


# ===========================================================================
# Stage A output sub-models  (EvidencePacket building blocks)
# ===========================================================================

class AnomalyDetail(BaseModel):
    """
    Raw discrepancy discovered by the Reconciler (reconciler.py).
    Corresponds to the 'anomaly' object inside each escalation packet.
    """
    account_id:     str = Field(..., description="Primary key of the affected account.")
    column_flagged: str = Field(..., description="Column name where the mismatch was detected.")
    expected_value: Any = Field(..., description="Ground-truth value from expected_target_truth.csv.")
    actual_value:   Any = Field(..., description="Erroneous value from actual_target_snowflake.csv.")


class BusinessContext(BaseModel):
    """Nested inside NodeMetadata.governance_tags."""
    intent:     str = Field(..., description="Plain-English description of the node's intended transformation.")
    owner_team: str = Field(..., description="Business team responsible for this node.")


class GovernanceTags(BaseModel):
    """Nested inside NodeMetadata."""
    data_sensitivity: DataSensitivity    = Field(..., description="Sensitivity classification of the fields touched by this node.")
    regulatory_scope: RegulatoryScope    = Field(..., description="Applicable compliance framework.")
    routing_note:     Optional[str]      = Field(None, description="Human-readable note explaining the routing rationale for this node (optional).")


class RoutingTripwires(BaseModel):
    """Nested inside NodeMetadata. Controls downstream routing behaviour."""
    escalate_if_null:           bool                   = Field(..., description="Whether null values from this node trigger mandatory escalation.")
    unrecognized_value_action:  UnrecognizedValueAction = Field(..., description="Action to take when an unrecognized value is encountered.")


class NodeMetadata(BaseModel):
    """
    Full governance metadata attached to a suspect node by the Localizer
    (localizer.py) and inherited from the pipeline manifest.
    """
    business_context:  BusinessContext  = Field(..., description="Intent and ownership information.")
    governance_tags:   GovernanceTags   = Field(..., description="Sensitivity and compliance classification.")
    routing_tripwires: RoutingTripwires = Field(..., description="Automated routing rules for anomalies produced by this node.")


class SuspectNode(BaseModel):
    """
    A single node in the causal trace chain produced by the Localizer.
    Corresponds to one element in the 'suspect_trace' array.
    """
    node_id:         str          = Field(..., description="Unique transform node identifier matching the pipeline manifest.")
    role:            str          = Field(..., description="Node role (always 'transformation' for manifest nodes).")
    execution_logic: str          = Field(..., description="Declared correct logic string from the manifest (Python code snippet).")
    metadata:        NodeMetadata = Field(..., description="Governance metadata for this node.")


class SandboxResult(BaseModel):
    """
    Result of running a single node's execution_logic through the
    Math Gatekeeper's restricted exec() sandbox (gatekeeper.py).
    Corresponds to one element in 'gatekeeper_enrichment.sandbox_results'.
    """
    node_id:                          str     = Field(..., description="Node whose logic was executed in the sandbox.")
    sandbox_success:                  bool    = Field(..., description="Whether exec() completed without raising an exception.")
    sandbox_value:                    Any     = Field(None, description="Scalar value produced by the sandbox for the flagged column.")
    sandbox_confirmed_correct_output: bool    = Field(..., description="True when sandbox_value matches expected_value within tolerance.")
    sandbox_error:                    str     = Field("",  description="Exception message if sandbox_success is False; empty string otherwise.")


class GatekeeperEnrichment(BaseModel):
    """
    Full enrichment block attached to the packet by the Math Gatekeeper.
    Corresponds to the 'gatekeeper_enrichment' object in escalation_queue.json.
    """
    sandbox_results:     list[SandboxResult] = Field(..., description="Per-node sandbox execution results.")
    reproduced_by_nodes: list[str]           = Field(..., description="Node IDs whose sandbox output confirmed correct declared logic.")
    ambiguity_detected:  bool                = Field(..., description="True when more than one node confirmed the correct output (math tie).")
    tripwire_hit:        bool                = Field(..., description="True when at least one governance tripwire fired on the culprit node.")
    tripwire_reason:     str                 = Field("",  description="Human-readable explanation of which tripwire(s) fired.")
    precedent_found:     bool                = Field(..., description="True when a past human decision exists for any reproduced node.")
    precedent_text:      str                 = Field("",  description="The precedent decision text retrieved from Precedent Memory DB.")


class EvidencePacket(BaseModel):
    """
    Complete Stage A output packet. Deserialises directly from
    data/escalation_queue.json. This is the primary input to Stage B.

    Field-by-field mapping to escalation_queue.json:
      packet_id             → str
      anomaly               → AnomalyDetail
      suspect_trace         → list[SuspectNode]
      routing_decision      → str   (localizer's initial routing hint)
      trace_depth           → int   (number of nodes in suspect_trace)
      gatekeeper_enrichment → GatekeeperEnrichment
      gatekeeper_routing    → GatekeeperRouting enum
      gatekeeper_reason     → str
    """
    packet_id:             str                  = Field(..., description="Unique packet identifier (e.g. 'PKT-000001').")
    anomaly:               AnomalyDetail        = Field(..., description="Raw cell-level discrepancy from the Reconciler.")
    suspect_trace:         list[SuspectNode]    = Field(..., description="Ordered causal chain from the Localizer (most recent cause first).")
    routing_decision:      str                  = Field(..., description="Initial routing decision from the Localizer.")
    trace_depth:           int                  = Field(..., ge=0, description="Number of suspect nodes in the causal trace.")
    gatekeeper_enrichment: GatekeeperEnrichment = Field(..., description="Math sandbox results and tripwire evaluation from Stage A.")
    gatekeeper_routing:    GatekeeperRouting    = Field(..., description="Final routing decision assigned by the Math Gatekeeper.")
    gatekeeper_reason:     str                  = Field(..., description="Full human-readable reason string for the gatekeeper's routing decision.")

    @field_validator("trace_depth")
    @classmethod
    def trace_depth_matches_trace(cls, v: int, info: Any) -> int:
        """Cross-validates that trace_depth equals len(suspect_trace)."""
        data = info.data
        if "suspect_trace" in data and v != len(data["suspect_trace"]):
            raise ValueError(
                f"trace_depth={v} does not match len(suspect_trace)={len(data['suspect_trace'])}"
            )
        return v


# ===========================================================================
# CoVe Step 1 — Hypothesis Draft
# ===========================================================================

class HypothesisDraft(BaseModel):
    """
    Output of CoVe Step 1: the LLM's initial proposed root-cause hypothesis.
    Generated by Tier 1 (NVIDIA NIM) from the EvidencePacket.

    JSON schema used in response_format for the LLM call:
      {
        "proposed_cause":           str,
        "cited_node_ids":           [str, ...],
        "cited_precedent_ids":      [str, ...],
        "initial_confidence":       float  (0.0–1.0),
        "supporting_evidence":      str,
        "assumed_business_rule":    str
      }
    """
    proposed_cause:        str        = Field(..., description="Plain-English root-cause statement for the observed anomaly.")
    cited_node_ids:        list[str]  = Field(default_factory=list, description="Node IDs from the suspect_trace that the hypothesis implicates.")
    cited_precedent_ids:   list[str]  = Field(default_factory=list, description="Precedent rule IDs that the hypothesis references (may be empty).")
    initial_confidence:    float      = Field(0.8, ge=0.0, le=1.0, description="Uncalibrated confidence score (0.0–1.0) before verification.")
    supporting_evidence:   str        = Field("",  description="Quoted fragments from execution_logic or metadata that support the hypothesis.")
    assumed_business_rule: str        = Field("",  description="The business rule the LLM assumes was violated (e.g. 'blank status → False').")


# ===========================================================================
# CoVe Step 2 & 3 — Verification Q&A
# ===========================================================================

class VerificationQA(BaseModel):
    """
    A single targeted question/answer pair used in CoVe Steps 2 and 3.

    Step 2 (Question Generation): The LLM generates questions designed to
    challenge or probe the hypothesis. `answer` is empty at this stage.

    Step 3 (Blind Verification): A separate LLM call (no access to the
    hypothesis) answers each question independently. `answer` is populated.

    JSON schema used in response_format:
      {
        "question_id":   str,
        "question":      str,
        "domain":        str,   ("business_logic" | "data_lineage" | "precedent" | "math")
        "answer":        str,
        "answer_source": str    ("execution_logic" | "metadata" | "precedent" | "inferred")
      }
    """
    question_id:   str  = Field(..., description="Unique identifier for this Q&A pair (e.g. 'Q-001').")
    question:      str  = Field(..., description="Targeted verification question challenging the hypothesis.")
    domain:        str  = Field("business_logic", description="Knowledge domain: 'business_logic', 'data_lineage', 'precedent', or 'math'.")
    answer:        str  = Field("",  description="Independent answer produced in the blind verification pass (empty during Step 2).")
    answer_source: str  = Field("inferred", description="Source the answering LLM cited: 'execution_logic', 'metadata', 'precedent', or 'inferred'.")


# ===========================================================================
# CoVe Step 4 — Self-Consistency Sample
# ===========================================================================

class SelfConsistencySample(BaseModel):
    """
    One independent verdict from the self-consistency sampling pass (Step 4).
    N samples are drawn; the majority verdict is used.

    JSON schema used in response_format:
      {
        "sample_index":     int,
        "verdict":          str,   ("CONFIRMED" | "AMBIGUOUS" | "RESOLUTION_FAILED")
        "confidence":       float,
        "deviation_note":   str
      }
    """
    sample_index:   int   = Field(..., ge=0, description="Zero-based index of this sample within the self-consistency batch.")
    verdict:        ReflectionOutcome = Field(..., description="This sample's verdict for the anomaly.")
    confidence:     float = Field(..., ge=0.0, le=1.0, description="Confidence score for this individual sample.")
    deviation_note: str   = Field("",  description="Any notable deviation from the majority hypothesis in this sample.")


# ===========================================================================
# CoVe Step 4b — Prosecutor / Defender / Judge debate (PDJ mode)
# ===========================================================================

class DebateStatement(BaseModel):
    """
    A single statement delivered by one participant in the PDJ debate.

    JSON schema used in response_format:
      {
        "role":       str,   ("PROSECUTOR" | "DEFENDER" | "JUDGE")
        "argument":   str,
        "verdict":    str,   ("CONFIRMED" | "AMBIGUOUS" | "RESOLUTION_FAILED")
        "confidence": float,
        "key_points": list[str]   (<=3 bullet-point summaries)
      }
    """
    role:       DebateRole        = Field(..., description="The speaker role in the debate.")
    argument:   str               = Field(..., description="Full written argument from this participant.")
    verdict:    ReflectionOutcome = Field(..., description="This participant's verdict.")
    confidence: float             = Field(..., ge=0.0, le=1.0, description="Self-reported confidence (0-1).")
    key_points: list[str]         = Field(default_factory=list, description="Up to 3 bullet-point summaries of the strongest points made.")


class PDJDebateRecord(BaseModel):
    """
    Full transcript of a Prosecutor / Defender / Judge debate for Step 4.

    Contains the three DebateStatements and surfaces the Judge's verdict +
    confidence as top-level fields for convenient downstream access.
    """
    prosecutor:       DebateStatement = Field(..., description="Prosecutor's argument (hypothesis IS correct).")
    defender:         DebateStatement = Field(..., description="Defender's argument (hypothesis is WRONG or overstated).")
    judge:            DebateStatement = Field(..., description="Judge's final ruling after reading both arguments.")
    judge_verdict:    ReflectionOutcome = Field(..., description="Convenience copy of judge.verdict.")
    judge_confidence: float             = Field(..., ge=0.0, le=1.0, description="Convenience copy of judge.confidence; replaces agreement_rate in Step 5.")


# ===========================================================================
# CoVe Step 5 — Calibrated Confidence
# ===========================================================================

class CalibratedConfidence(BaseModel):
    """
    Output of CoVe Step 5: the critique-calibration pass that reconciles the
    initial hypothesis against the blind verification Q&A answers and the
    self-consistency sample majority.

    JSON schema used in response_format:
      {
        "agreement_rate":              float,   (0.0–1.0)
        "critique_adjustment":         float,   (-1.0–1.0, signed delta applied to initial_confidence)
        "final_calibrated_confidence": float,   (0.0–1.0)
        "justification":               str,
        "overriding_evidence":         str | null
      }
    """
    agreement_rate:              float           = Field(..., ge=0.0, le=1.0,  description="Fraction of verification Q&A answers consistent with the hypothesis.")
    critique_adjustment:         float           = Field(..., ge=-1.0, le=1.0, description="Signed delta applied by the critique pass (positive = more confident, negative = less).")
    final_calibrated_confidence: float           = Field(..., ge=0.0, le=1.0,  description="Final confidence score after calibration.")
    justification:               str             = Field(..., description="Prose explanation of why the calibration adjusted confidence up or down.")
    overriding_evidence:         Optional[str]   = Field(None, description="Any specific evidence that overrode the majority verdict (null if none).")

    @model_validator(mode="after")
    def confidence_arithmetic_is_plausible(self) -> "CalibratedConfidence":
        """
        Ensures final_calibrated_confidence is strictly bounded between 0.0 and 1.0.
        Clamps any minor LLM arithmetic or rounding drift rather than rejecting the output.
        """
        self.final_calibrated_confidence = max(0.0, min(1.0, float(self.final_calibrated_confidence)))
        self.agreement_rate = max(0.0, min(1.0, float(self.agreement_rate)))
        self.critique_adjustment = max(-1.0, min(1.0, float(self.critique_adjustment)))
        return self


# ===========================================================================
# CoVe Step 6 — Stage B Verdict (full packaged output)
# ===========================================================================

class CrossCheckResult(BaseModel):
    """
    Result of a single cross-check call to a different model tier (Step 6).
    Used to record whether Tier 2 / Tier 3 agreed with the primary verdict.
    """
    tier:       int   = Field(..., ge=1, le=3, description="Model tier used for this cross-check (1=NIM, 2=Groq, 3=OpenRouter).")
    model_id:   str   = Field(..., description="Specific model identifier used (e.g. 'meta/llama-3.1-70b-instruct').")
    verdict:    ReflectionOutcome = Field(..., description="This tier's independent verdict.")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Confidence score returned by this tier.")
    agrees:     bool  = Field(..., description="True if this tier's verdict matches the primary (Tier 1) verdict.")


class StageBVerdict(BaseModel):
    """
    Final, fully-packaged output of the Stage B AI Judge for a single
    EvidencePacket. Written to the Stage B output queue.

    Contains the complete audit trail of the 6-step CoVe pipeline:
      - hypothesis:           Step 1 output
      - verification_qa:      Steps 2 + 3 output (questions + blind answers)
      - consistency_samples:  Step 4 output
      - calibrated_confidence: Step 5 output
      - reflection_outcome:   Step 6 final verdict
      - cross_check_results:  Step 6 cross-tier validation
      - lambda_threshold:     Dynamic λ used in the Trust-or-Escalate gate
      - trusted:              True if final_calibrated_confidence >= lambda_threshold
    """
    packet_id:             str                     = Field(..., description="Echoed from the input EvidencePacket for traceability.")
    hypothesis:            HypothesisDraft         = Field(..., description="Step 1: Initial root-cause hypothesis.")
    verification_qa:       list[VerificationQA]    = Field(..., description="Steps 2+3: Verification questions with blind answers.")
    consistency_samples:   list[SelfConsistencySample] = Field(..., description="Step 4: Self-consistency sample set.")
    calibrated_confidence: CalibratedConfidence    = Field(..., description="Step 5: Critique-calibrated final confidence.")
    reflection_outcome:    ReflectionOutcome       = Field(..., description="Step 6: Final verdict (CONFIRMED / AMBIGUOUS / RESOLUTION_FAILED).")
    cross_check_results:   list[CrossCheckResult]  = Field(default_factory=list, description="Step 6: Cross-tier validation results.")
    lambda_threshold:      float                   = Field(..., ge=0.0, le=1.0, description="Dynamic λ threshold used in the Trust-or-Escalate gate for this packet.")
    trusted:               bool                    = Field(..., description="True when final_calibrated_confidence >= lambda_threshold.")
    primary_model_id:      str                     = Field(..., description="Model identifier used for the primary CoVe run (Tier 1).")
    processing_notes:      list[str]               = Field(default_factory=list, description="Ordered log of processing events (tier fallbacks, retries, warnings).")
    pdj_debate:            Optional[PDJDebateRecord] = Field(None, description="Full PDJ debate transcript (Step 4b). None when running in self_consistency mode.")

    @model_validator(mode="after")
    def trusted_is_consistent_with_confidence_and_lambda(self) -> "StageBVerdict":
        """Validates that 'trusted' correctly reflects the λ comparison."""
        expected_trusted = self.calibrated_confidence.final_calibrated_confidence >= self.lambda_threshold
        if self.trusted != expected_trusted:
            raise ValueError(
                f"trusted={self.trusted} is inconsistent with "
                f"final_calibrated_confidence={self.calibrated_confidence.final_calibrated_confidence:.3f} "
                f">= lambda_threshold={self.lambda_threshold:.3f} "
                f"(expected trusted={expected_trusted})."
            )
        return self
