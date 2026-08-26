"""
models.py — Pydantic response schemas shared across all AEGIS API routers.
"""
from __future__ import annotations
from typing import Any, Optional
from pydantic import BaseModel


class AnomalyDetail(BaseModel):
    account_id: Optional[str] = None
    column_flagged: Optional[str] = None
    expected_value: Any = None
    actual_value: Any = None
    delta: Any = None
    severity: Optional[str] = None


class GovernanceTags(BaseModel):
    data_sensitivity: Optional[str] = None
    regulatory_scope: Optional[str] = None


class RoutingTripwires(BaseModel):
    escalate_if_null: Optional[bool] = None
    unrecognized_value_action: Optional[str] = None


class NodeMetadata(BaseModel):
    governance_tags: Optional[GovernanceTags] = None
    routing_tripwires: Optional[RoutingTripwires] = None
    business_context: Optional[dict] = None


class SuspectNode(BaseModel):
    node_id: str
    role: Optional[str] = None
    execution_logic: Optional[str] = None
    metadata: Optional[NodeMetadata] = None


class GatekeeperEnrichment(BaseModel):
    tripwire_hit: bool = False
    tripwire_reason: Optional[str] = None
    precedent_found: bool = False
    precedent_text: Optional[str] = None
    ambiguity_detected: bool = False
    reproduced_by_nodes: list[str] = []


class VerificationQA(BaseModel):
    question_id: Optional[str] = None
    domain: Optional[str] = None
    question: Optional[str] = None
    answer: Optional[str] = None
    answer_source: Optional[str] = None


class ConsistencySample(BaseModel):
    sample_index: int = 0
    verdict: Optional[str] = None
    confidence: float = 0.0
    deviation_note: Optional[str] = None


class CalibratedConfidence(BaseModel):
    agreement_rate: float = 0.0
    critique_adjustment: float = 0.0
    final_calibrated_confidence: float = 0.0
    justification: Optional[str] = None


class CrossCheckResult(BaseModel):
    tier: int = 2
    model_id: Optional[str] = None
    verdict: Optional[str] = None
    agrees: bool = False


class PDJParticipant(BaseModel):
    verdict: Optional[str] = None
    confidence: float = 0.0
    argument: Optional[str] = None
    key_points: list[str] = []


class PDJDebate(BaseModel):
    prosecutor: Optional[PDJParticipant] = None
    defender: Optional[PDJParticipant] = None
    judge: Optional[PDJParticipant] = None


class EvidencePacketOut(BaseModel):
    packet_id: str
    anomaly: Optional[AnomalyDetail] = None
    suspect_trace: list[SuspectNode] = []
    gatekeeper_enrichment: Optional[GatekeeperEnrichment] = None
    gatekeeper_reason: Optional[str] = None


class VerdictOut(BaseModel):
    packet_id: str
    reflection_outcome: str
    trusted: bool = False
    lambda_threshold: float = 0.75
    calibrated_confidence: Optional[CalibratedConfidence] = None
    hypothesis: Optional[dict] = None
    verification_qa: list[VerificationQA] = []
    consistency_samples: list[ConsistencySample] = []
    cross_check_results: list[CrossCheckResult] = []
    pdj_debate: Optional[PDJDebate] = None
    processing_notes: list[str] = []


class QueueItem(BaseModel):
    packet_id: str
    reflection_outcome: str
    trusted: bool = False
    confidence: float = 0.0


class QueueResponse(BaseModel):
    items: list[QueueItem]
    total: int


class PacketDetailResponse(BaseModel):
    verdict: VerdictOut
    packet: EvidencePacketOut
    legacy_row: Optional[dict] = None


class SimulateRequest(BaseModel):
    execution_logic: str
    legacy_row: dict
    column_flagged: str


class SimulateResponse(BaseModel):
    success: bool
    value: Any = None
    error: Optional[str] = None


class ConflictCheckRequest(BaseModel):
    proposed_correction: str
    execution_logic: str


class ConflictCheckResponse(BaseModel):
    has_conflict: bool
    conflict_reason: str = ""


class ConfirmRequest(BaseModel):
    packet_id: str
    reviewer_name: str


class OverrideRequest(BaseModel):
    packet_id: str
    reviewer_name: str
    correction_text: str
    execution_logic: str


class ResolutionResponse(BaseModel):
    success: bool
    message: str
    new_lambda: Optional[float] = None


class CalibrationBin(BaseModel):
    bin_center: float
    mean_confidence: float
    mean_accuracy: float
    count: int


class TimelinePoint(BaseModel):
    timestamp: str
    confidence: float
    outcome: str
    synthetic: bool = False


class TradeoffPoint(BaseModel):
    lam: float
    auto_rate: float
    risk_leakage: float


class ConfidenceHistBin(BaseModel):
    bin_start: float
    bin_end: float
    auto_approved: int   # conf >= lambda
    human_review: int    # conf < lambda


class DashboardStatsResponse(BaseModel):
    total: int
    confirmed: int
    ambiguous: int
    failed: int
    avg_confidence: float
    avg_processing_time: float
    ece: float
    tier2_rate: float
    avg_crosschecks: float
    current_lambda: float
    n_real: int
    n_synthetic: int
    calibration_bins: list[CalibrationBin]
    simulator_metrics: dict
    automation_rate: float
    risk_leakage: float
    hours_saved: float
    cost_saved: float
    timeline_points: list[TimelinePoint] = []
    tradeoff_curve: list[TradeoffPoint] = []
    confidence_histogram: list[ConfidenceHistBin] = []


class LambdaUpdateRequest(BaseModel):
    new_lambda: float


class LambdaUpdateResponse(BaseModel):
    success: bool
    new_lambda: float
    message: str


class PipelineRunRequest(BaseModel):
    n_accounts: int = 30
    bugs_enabled: list[str] = []


class StageResult(BaseModel):
    stage: str
    status: str  # "done" | "error"
    message: str
    duration_s: float = 0.0
