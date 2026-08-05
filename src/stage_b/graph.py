"""
graph.py
========
AEGIS Sentinel -- LangGraph State Machine for Stage B

Replaces the sequential pipeline.py run loop with a proper graph that:
  * Persists state to SQLite after every node (crash-resume from last step)
  * Interrupts before node_save_memory when human review is needed
  * Lets Streamlit be a "remote control" -- read paused state, inject human
    note, resume the graph with a single graph.invoke(None, config) call

Graph topology:
    START
      |
    [node_hypothesis]
      |
    [node_verification_questions]
      |
    [node_blind_verification]
      |
    [node_self_consistency]
      |
    [node_critique]
      |
    [node_trust_gate]   <- conditional fan-out
      |          |
  [node_tier2]  [node_save_memory]  <- auto-confirm path (no interrupt)
      |
  route_after_tier2 --[agrees]---> INTERRUPT ---> [node_save_memory]
                   ---[disagrees]-> [node_tier3] -> INTERRUPT -> [node_save_memory]

Interrupt fires (before node_save_memory) when:
  - outcome is AMBIGUOUS (Tier 2 fired but agreed with Tier 1)
  - outcome is AMBIGUOUS and Tier 3 was needed
  - outcome is RESOLUTION_FAILED (Option B -- human review on ALL failures)

Auto-saves (no interrupt) when:
  - outcome is CONFIRMED AND trusted == True

IMPORTANT: All reasoning logic lives in pipeline.py / StageBJudge. This
file contains only orchestration -- node wrappers, routing, and graph wiring.
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from pathlib import Path

from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.sqlite import SqliteSaver
from typing_extensions import TypedDict

from stage_b.schemas import (
    EvidencePacket,
    HypothesisDraft,
    PDJDebateRecord,
    VerificationQA,
    SelfConsistencySample,
    CalibratedConfidence,
    CrossCheckResult,
    StageBVerdict,
    ReflectionOutcome,
)
from stage_b.pipeline import StageBJudge, _compute_lambda
from stage_b.dashboard_log import append_verdict_row, update_human_agreement
from stage_b.trust_gate import TrustGate  # noqa: F401 (imported for type hints)

logger = logging.getLogger(__name__)

# -- Paths -------------------------------------------------------------------
_ROOT    = Path(__file__).resolve().parent.parent.parent
_DB_PATH = _ROOT / "data" / "aegis_checkpoints.db"


# ===========================================================================
# State definition
# ===========================================================================

class AegisState(TypedDict):
    """
    The single state object that travels through all graph nodes.

    All Pydantic models are stored as plain dicts (via .model_dump()) so
    LangGraph can serialise them to SQLite without custom serialisers.
    Re-validation from the dict happens inside each node.
    """
    # -- Input ---------------------------------------------------------------
    packet_id:              str
    evidence_packet:        dict          # raw JSON dict from escalation queue

    # -- Step 1 output -------------------------------------------------------
    hypothesis:             dict | None   # HypothesisDraft.model_dump()

    # -- Step 2 output -------------------------------------------------------
    verification_questions: list | None   # list[VerificationQA.model_dump()]

    # -- Step 3 output -------------------------------------------------------
    answered_qa:            list | None

    # -- Step 4 output -------------------------------------------------------
    consistency_samples:    list | None
    agreement_rate:         float | None
    pdj_debate:             dict | None   # PDJDebateRecord.model_dump(), None in legacy mode
    step4_mode:             str  | None   # "self_consistency" or "pdj" (recorded at run time)

    # -- Step 5 output -------------------------------------------------------
    calibrated_confidence:  dict | None   # CalibratedConfidence.model_dump()

    # -- Step 6 outputs ------------------------------------------------------
    lambda_threshold:       float | None
    cross_check_results:    list | None   # list[CrossCheckResult.model_dump()]
    final_outcome:          str | None    # ReflectionOutcome.value
    trusted:                bool | None
    gate_needs_crosscheck:  bool | None

    # -- Human review (empty until interrupt; injected by Streamlit) ---------
    human_override_note:    str           # "" = confirmed, non-empty = override
    reviewer_name:          str

    # -- Meta ----------------------------------------------------------------
    processing_notes:       list[str]
    error:                  str | None
    elapsed_s:              float | None


# -- Shared judge instance (reused across nodes in same process invocation) --
_judge = StageBJudge()


def _packet(state: AegisState) -> EvidencePacket:
    """Deserialise the evidence_packet dict back to an EvidencePacket."""
    return EvidencePacket.model_validate(state["evidence_packet"])


# ===========================================================================
# Node functions
# ===========================================================================

def node_hypothesis(state: AegisState) -> dict:
    """Step 1 -- Hypothesis Draft (Tier 1, full context)."""
    logger.info("[Graph] node_hypothesis -- %s", state["packet_id"])
    packet = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    result = _judge._step1_hypothesis(packet, notes)
    return {
        "hypothesis":       result.model_dump(mode="json"),
        "processing_notes": notes,
    }


def node_verification_questions(state: AegisState) -> dict:
    """Step 2 -- Generate 2-4 verification questions (no hypothesis in context)."""
    logger.info("[Graph] node_verification_questions -- %s", state["packet_id"])
    packet = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    result = _judge._step2_verification_questions(packet, notes)
    return {
        "verification_questions": [q.model_dump(mode="json") for q in result],
        "processing_notes":       notes,
    }


def node_blind_verification(state: AegisState) -> dict:
    """Step 3 -- Blind answers to Step 2 questions (no hypothesis in context)."""
    logger.info("[Graph] node_blind_verification -- %s", state["packet_id"])
    packet    = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    questions = [VerificationQA.model_validate(q) for q in state["verification_questions"]]
    result    = _judge._step3_blind_verification(packet, questions, notes)
    return {
        "answered_qa":      [q.model_dump(mode="json") for q in result],
        "processing_notes": notes,
    }


def node_self_consistency(state: AegisState) -> dict:
    """Step 4a -- Self-consistency sampling (3 independent calls at temp=0.3)."""
    logger.info("[Graph] node_self_consistency -- %s", state["packet_id"])
    packet     = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    hypothesis = HypothesisDraft.model_validate(state["hypothesis"])
    answered   = [VerificationQA.model_validate(q) for q in state["answered_qa"]]
    samples, agreement_rate = _judge._step4_self_consistency(
        packet, hypothesis, answered, notes
    )
    return {
        "consistency_samples": [s.model_dump(mode="json") for s in samples],
        "agreement_rate":      agreement_rate,
        "pdj_debate":          None,
        "step4_mode":          "self_consistency",
        "processing_notes":    notes,
    }


def node_pdj_debate(state: AegisState) -> dict:
    """Step 4b -- Prosecutor/Defender/Judge adversarial debate."""
    logger.info("[Graph] node_pdj_debate -- %s", state["packet_id"])
    packet     = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    hypothesis = HypothesisDraft.model_validate(state["hypothesis"])
    answered   = [VerificationQA.model_validate(q) for q in state["answered_qa"]]
    samples, agreement_rate, debate = _judge._step4_pdj(
        packet, hypothesis, answered, notes
    )
    return {
        "consistency_samples": [s.model_dump(mode="json") for s in samples],
        "agreement_rate":      agreement_rate,
        "pdj_debate":          debate.model_dump(mode="json"),
        "step4_mode":          "pdj",
        "processing_notes":    notes,
    }


def node_critique(state: AegisState) -> dict:
    """Step 5 -- Critique-Calibration (adjusts confidence using agreement rate)."""
    logger.info("[Graph] node_critique -- %s", state["packet_id"])
    packet     = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    hypothesis = HypothesisDraft.model_validate(state["hypothesis"])
    answered   = [VerificationQA.model_validate(q) for q in state["answered_qa"]]
    result     = _judge._step5_calibration(
        packet, hypothesis, answered, state["agreement_rate"], notes
    )
    return {
        "calibrated_confidence": result.model_dump(mode="json"),
        "processing_notes":      notes,
    }


def node_trust_gate(state: AegisState) -> dict:
    """
    Step 6a -- Trust Gate decision.

    Computes lambda, runs TrustGate.decide(), records routing decision.
    Does NOT run Tier 2/3 -- those are separate nodes for clean checkpointing.
    """
    logger.info("[Graph] node_trust_gate -- %s", state["packet_id"])
    packet     = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    calibrated = CalibratedConfidence.model_validate(state["calibrated_confidence"])
    agreement_rate = state["agreement_rate"]

    lambda_threshold   = _compute_lambda(packet)
    lambda_low         = float(os.environ.get("STAGE_B_LAMBDA_LOW", "0.50"))
    consistency_failed = (agreement_rate == 0.0)

    gate = _judge.trust_gate.decide(
        confidence=calibrated.final_calibrated_confidence,
        lambda_threshold=lambda_threshold,
        lambda_low=lambda_low,
        consistency_failed=consistency_failed,
    )

    note = (
        f"TrustGate: outcome={gate.outcome.value} | "
        f"needs_crosscheck={gate.needs_crosscheck} | "
        f"reason={gate.reason}"
    )
    notes.append(note)
    logger.info("[Graph] %s | %s", state["packet_id"], note)

    return {
        "lambda_threshold":      lambda_threshold,
        "final_outcome":         gate.outcome.value,
        "trusted":               gate.trusted,
        "gate_needs_crosscheck": gate.needs_crosscheck,
        "cross_check_results":   [],
        "processing_notes":      notes,
    }


def node_tier2(state: AegisState) -> dict:
    """Step 6b -- Tier 2 (Groq) crosscheck when gate says AMBIGUOUS."""
    logger.info("[Graph] node_tier2 -- %s", state["packet_id"])
    packet     = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    hypothesis = HypothesisDraft.model_validate(state["hypothesis"])
    answered   = [VerificationQA.model_validate(q) for q in state["answered_qa"]]
    samples    = [SelfConsistencySample.model_validate(s) for s in state["consistency_samples"]]

    verdict_counts: Counter = Counter(s.verdict.value for s in samples)
    tier1_majority = ReflectionOutcome(verdict_counts.most_common(1)[0][0])

    tier2_sample = _judge._crosscheck_call(
        packet=packet,
        hypothesis=hypothesis,
        answered_qa=answered,
        tier=_judge._CROSSCHECK_TIER,
        arbiter_label="Tier 2 (Groq)",
        tiebreaker_context=None,
    )
    tier2_model  = os.environ.get("STAGE_B_TIER2_MODEL", "llama-3.3-70b-versatile")
    tier2_agrees = (tier2_sample.verdict == tier1_majority)

    tier2_result = CrossCheckResult(
        tier=2,
        model_id=tier2_model,
        verdict=tier2_sample.verdict,
        confidence=tier2_sample.confidence,
        agrees=tier2_agrees,
    )

    existing_cc = list(state.get("cross_check_results") or [])
    existing_cc.append(tier2_result.model_dump(mode="json"))

    note = (
        f"Tier2: verdict={tier2_sample.verdict.value} | "
        f"confidence={tier2_sample.confidence:.3f} | "
        f"agrees_with_tier1={tier2_agrees}"
    )
    notes.append(note)
    logger.info("[Graph] %s | %s", state["packet_id"], note)

    return {
        "cross_check_results": existing_cc,
        "processing_notes":    notes,
    }


def node_tier3(state: AegisState) -> dict:
    """Step 6c -- Tier 3 (OpenRouter) tiebreaker when Tier 2 disagrees."""
    logger.info("[Graph] node_tier3 -- %s", state["packet_id"])
    packet     = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    hypothesis = HypothesisDraft.model_validate(state["hypothesis"])
    answered   = [VerificationQA.model_validate(q) for q in state["answered_qa"]]
    samples    = [SelfConsistencySample.model_validate(s) for s in state["consistency_samples"]]
    cc_list    = [CrossCheckResult.model_validate(c) for c in (state.get("cross_check_results") or [])]

    verdict_counts: Counter = Counter(s.verdict.value for s in samples)
    tier1_majority = ReflectionOutcome(verdict_counts.most_common(1)[0][0])
    tier2_verdict  = cc_list[-1].verdict if cc_list else tier1_majority

    tier3_sample = _judge._crosscheck_call(
        packet=packet,
        hypothesis=hypothesis,
        answered_qa=answered,
        tier=_judge._TIEBREAKER_TIER,
        arbiter_label="Tier 3 (OpenRouter)",
        tiebreaker_context=(
            f"Tier 1 verdict: {tier1_majority.value}\n"
            f"Tier 2 verdict: {tier2_verdict.value}\n"
            "These verdicts conflict. As the final arbiter, provide your independent verdict."
        ),
    )
    tier3_model  = os.environ.get("STAGE_B_TIER3_MODEL", "anthropic/claude-sonnet-5")
    tier3_agrees = (tier3_sample.verdict == tier1_majority)

    tier3_result = CrossCheckResult(
        tier=3,
        model_id=tier3_model,
        verdict=tier3_sample.verdict,
        confidence=tier3_sample.confidence,
        agrees=tier3_agrees,
    )

    existing_cc = list(state.get("cross_check_results") or [])
    existing_cc.append(tier3_result.model_dump(mode="json"))

    note = (
        f"Tier3: verdict={tier3_sample.verdict.value} | "
        f"confidence={tier3_sample.confidence:.3f} | "
        f"sides_with_tier1={tier3_agrees}"
    )
    notes.append(note)
    logger.info("[Graph] %s | %s", state["packet_id"], note)

    return {
        "cross_check_results": existing_cc,
        "final_outcome":       tier3_sample.verdict.value,  # Tier 3 is final word
        "processing_notes":    notes,
    }


def node_save_memory(state: AegisState) -> dict:
    """
    Final node: assemble StageBVerdict, write to accuracy_log.csv, and
    (if human has reviewed) write human_agreement_flag.

    Runs after human review for AMBIGUOUS/RESOLUTION_FAILED packets.
    Runs immediately (no interrupt) for trusted CONFIRMED packets.
    """
    logger.info("[Graph] node_save_memory -- %s", state["packet_id"])
    packet     = _packet(state)
    notes: list[str] = list(state["processing_notes"])
    hypothesis = HypothesisDraft.model_validate(state["hypothesis"])
    answered   = [VerificationQA.model_validate(q) for q in state["answered_qa"]]
    samples    = [SelfConsistencySample.model_validate(s) for s in state["consistency_samples"]]
    calibrated = CalibratedConfidence.model_validate(state["calibrated_confidence"])
    cc_list    = [CrossCheckResult.model_validate(c) for c in (state.get("cross_check_results") or [])]

    # Deserialise PDJ debate if present
    raw_pdj = state.get("pdj_debate")
    pdj_debate = PDJDebateRecord.model_validate(raw_pdj) if raw_pdj else None

    final_outcome    = ReflectionOutcome(state["final_outcome"])
    lambda_threshold = state["lambda_threshold"]
    trusted          = state["trusted"]

    # Handle Tier 3 CONFIRMED override (same schema-invariant logic as pipeline.py)
    if final_outcome == ReflectionOutcome.CONFIRMED and not trusted:
        notes.append(
            "Tier 3 CONFIRMED override -- trusted set True despite "
            f"confidence {calibrated.final_calibrated_confidence:.3f} < "
            f"lambda {lambda_threshold:.3f}. Lambda lowered to match."
        )
        lambda_threshold = calibrated.final_calibrated_confidence
        trusted = True

    primary_model_id = os.environ.get(
        "STAGE_B_TIER1_MODEL", "nvidia/nemotron-3-super-120b-a12b"
    )

    verdict = StageBVerdict(
        packet_id=packet.packet_id,
        hypothesis=hypothesis,
        verification_qa=answered,
        consistency_samples=samples,
        calibrated_confidence=calibrated,
        reflection_outcome=final_outcome,
        cross_check_results=cc_list,
        lambda_threshold=lambda_threshold,
        trusted=trusted,
        primary_model_id=primary_model_id,
        processing_notes=notes,
        pdj_debate=pdj_debate,
    )

    elapsed = state.get("elapsed_s") or 0.0
    append_verdict_row(verdict, packet, processing_time_s=elapsed)

    # Record human agreement if a reviewer has acted
    if state.get("reviewer_name"):
        agreed = not bool(state.get("human_override_note", "").strip())
        update_human_agreement(packet.packet_id, agreed=agreed)
        logger.info(
            "[Graph] human_agreement recorded -- pid=%s agreed=%s reviewer=%s",
            packet.packet_id, agreed, state["reviewer_name"],
        )

    notes.append(f"Saved to accuracy_log -- outcome={final_outcome.value}")
    logger.info("[Graph] node_save_memory complete -- %s", state["packet_id"])

    return {"processing_notes": notes}


def node_auto_save(state: AegisState) -> dict:
    """
    Identical to node_save_memory but NOT in the interrupt_before list.

    Routes exclusively from CONFIRMED + trusted packets so they are written
    to accuracy_log immediately without any human pause.
    The interrupt_before=["node_save_memory"] never applies to this node.
    """
    return node_save_memory(state)


# ===========================================================================
# Routing functions (conditional edges)
# ===========================================================================

def route_step4(state: AegisState) -> str:  # noqa: ARG001
    """
    Choose Step 4 mode from the STAGE_B_STEP4_MODE env-var.

    Returns:
        "self_consistency" -- legacy 3-sample majority-vote (default)
        "pdj"              -- Prosecutor/Defender/Judge adversarial debate
    """
    mode = os.environ.get("STAGE_B_STEP4_MODE", "self_consistency").lower().strip()
    if mode == "pdj":
        logger.info("[Graph] route_step4 -> pdj")
        return "pdj"
    logger.info("[Graph] route_step4 -> self_consistency")
    return "self_consistency"


def route_after_trust_gate(state: AegisState) -> str:
    """
    After the Trust Gate decision, choose next node:
      - CONFIRMED + trusted    -> "auto_save"   (no crosscheck, no interrupt)
      - AMBIGUOUS              -> "tier2"        (Groq crosscheck)
      - RESOLUTION_FAILED      -> "await_human" (Option B: interrupt always)
    """
    outcome  = state.get("final_outcome", "")
    needs_cc = state.get("gate_needs_crosscheck", False)

    if outcome == ReflectionOutcome.CONFIRMED.value and not needs_cc:
        return "auto_save"

    if outcome == ReflectionOutcome.AMBIGUOUS.value and needs_cc:
        return "tier2"

    # RESOLUTION_FAILED (or any unrecognised outcome)
    return "await_human"


def route_after_tier2(state: AegisState) -> str:
    """
    After Tier 2 crosscheck:
      - Tier 2 agrees    -> "await_human" (interrupt: AMBIGUOUS needs review)
      - Tier 2 disagrees -> "tier3"       (escalate to tiebreaker)
    """
    cc_list = [CrossCheckResult.model_validate(c)
               for c in (state.get("cross_check_results") or [])]
    tier2_result = next((c for c in cc_list if c.tier == 2), None)

    if tier2_result and tier2_result.agrees:
        return "await_human"
    return "tier3"


def route_after_tier3(state: AegisState) -> str:
    """Tier 3 always routes to human review -- it is the final AI word."""
    return "await_human"


# ===========================================================================
# Graph builder
# ===========================================================================

def build_graph(checkpointer: SqliteSaver):
    """
    Assemble and compile the AEGIS Stage B LangGraph state machine.

    Args:
        checkpointer: A SqliteSaver instance for state persistence.

    Returns:
        A compiled LangGraph graph ready for graph.invoke() / graph.stream().
    """
    builder = StateGraph(AegisState)

    # -- Register nodes ------------------------------------------------------
    builder.add_node("node_hypothesis",             node_hypothesis)
    builder.add_node("node_verification_questions", node_verification_questions)
    builder.add_node("node_blind_verification",     node_blind_verification)
    builder.add_node("node_self_consistency",       node_self_consistency)
    builder.add_node("node_pdj_debate",             node_pdj_debate)
    builder.add_node("node_critique",               node_critique)
    builder.add_node("node_trust_gate",             node_trust_gate)
    builder.add_node("node_tier2",                  node_tier2)
    builder.add_node("node_tier3",                  node_tier3)
    builder.add_node("node_save_memory",            node_save_memory)   # HITL path
    builder.add_node("node_auto_save",              node_auto_save)     # auto-confirm (no interrupt)

    # -- Linear backbone up to Step 3 ----------------------------------------
    builder.add_edge(START,                          "node_hypothesis")
    builder.add_edge("node_hypothesis",              "node_verification_questions")
    builder.add_edge("node_verification_questions",  "node_blind_verification")

    # -- Step 4 conditional branch (self_consistency vs pdj) -----------------
    builder.add_conditional_edges(
        "node_blind_verification",
        route_step4,
        {
            "self_consistency": "node_self_consistency",
            "pdj":              "node_pdj_debate",
        },
    )
    builder.add_edge("node_self_consistency",        "node_critique")
    builder.add_edge("node_pdj_debate",              "node_critique")
    builder.add_edge("node_critique",                "node_trust_gate")

    # -- Conditional fan-out from Trust Gate ---------------------------------
    # "auto_save" -> node_auto_save  (no interrupt, CONFIRMED/trusted)
    # "tier2"     -> node_tier2      (Groq crosscheck for AMBIGUOUS)
    # "await_human" -> node_save_memory (interrupt fires here, RESOLUTION_FAILED)
    builder.add_conditional_edges(
        "node_trust_gate",
        route_after_trust_gate,
        {
            "auto_save":   "node_auto_save",   # CONFIRMED -- no interrupt
            "tier2":       "node_tier2",
            "await_human": "node_save_memory", # RESOLUTION_FAILED -- interrupt fires
        },
    )

    # -- Tier 2 -> conditional -----------------------------------------------
    builder.add_conditional_edges(
        "node_tier2",
        route_after_tier2,
        {
            "await_human": "node_save_memory", # AMBIGUOUS confirmed by Tier 2 -- interrupt
            "tier3":       "node_tier3",
        },
    )

    # -- Tier 3 -> always pause for human ------------------------------------
    builder.add_conditional_edges(
        "node_tier3",
        route_after_tier3,
        {
            "await_human": "node_save_memory",
        },
    )

    # -- Edge endings --------------------------------------------------------
    builder.add_edge("node_auto_save",   END)
    builder.add_edge("node_save_memory", END)

    # interrupt_before=["node_save_memory"] ONLY affects the HITL path.
    # node_auto_save is excluded, so CONFIRMED packets never pause.
    return builder.compile(
        checkpointer=checkpointer,
        interrupt_before=["node_save_memory"],
    )


# ===========================================================================
# Checkpointer factory
# ===========================================================================

def get_checkpointer():
    """
    Return a SqliteSaver context manager for data/aegis_checkpoints.db.

    Usage::

        with get_checkpointer() as cp:
            graph = build_graph(cp)
            result = graph.invoke(state, config)

    The context manager opens the SQLite connection on enter and closes it on
    exit. Tables are created automatically on first use.
    """
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver.from_conn_string(str(_DB_PATH))


# ===========================================================================
# Convenience: build a ready-to-use (graph, checkpointer) pair
# ===========================================================================

class _GraphResources:
    """
    Holds an open SqliteSaver connection and a compiled graph.
    Use as a context manager::

        with _GraphResources() as res:
            res.graph.invoke(state, config)
    """
    def __init__(self):
        self._cm  = get_checkpointer()
        self.cp   = None
        self.graph = None

    def __enter__(self):
        self.cp    = self._cm.__enter__()
        self.graph = build_graph(self.cp)
        return self

    def __exit__(self, *args):
        self._cm.__exit__(*args)


def get_graph():
    """
    Returns a (compiled_graph, checkpointer_cm) tuple.

    The *caller* is responsible for keeping the checkpointer open::

        graph, cp_cm = get_graph()
        with cp_cm as cp:
            result = graph.invoke(state, config)

    For convenience, use _GraphResources instead::

        with _GraphResources() as res:
            result = res.graph.invoke(state, config)
    """
    cp_cm = get_checkpointer()
    with cp_cm as cp:
        graph = build_graph(cp)
    # NOTE: graph is compiled with the saver; subsequent invoke() calls
    # that pass a config still need the checkpointer open.  Callers should
    # use _GraphResources for long-lived usage or re-enter the cm per call.
    return graph, cp_cm


# ===========================================================================
# Initial state factory
# ===========================================================================

def make_initial_state(raw_packet: dict) -> AegisState:
    """
    Build a fresh AegisState from a raw escalation-queue dict.

    Args:
        raw_packet: The JSON dict from escalation_queue.json (one item).

    Returns:
        AegisState ready to be passed as the first argument to graph.invoke().
    """
    pid = raw_packet.get("packet_id", "UNKNOWN")
    return AegisState(
        packet_id=pid,
        evidence_packet=raw_packet,
        hypothesis=None,
        verification_questions=None,
        answered_qa=None,
        consistency_samples=None,
        agreement_rate=None,
        pdj_debate=None,
        step4_mode=None,
        calibrated_confidence=None,
        lambda_threshold=None,
        cross_check_results=None,
        final_outcome=None,
        trusted=None,
        gate_needs_crosscheck=None,
        human_override_note="",
        reviewer_name="",
        processing_notes=[],
        error=None,
        elapsed_s=None,
    )