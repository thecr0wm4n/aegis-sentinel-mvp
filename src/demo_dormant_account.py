"""
demo_dormant_account.py
=======================
AEGIS Sentinel — Stage B Live Demo: Dormant Account Edge Case

A CLI script for executive / supervisor review. Runs a realistic
"Dormant Account" evidence packet through the live Stage B pipeline
and prints a fully formatted, step-by-step reasoning transcript to
the terminal — showing the AI formulating a hypothesis, probing it
with independent questions, answering those questions without access
to its own hypothesis, voting on a verdict three times, and then
calibrating its own confidence.

Usage
-----
    # From project root:
    .venv/Scripts/python.exe src/demo_dormant_account.py

    # With verbose gateway logs (shows all HTTP calls and timing):
    .venv/Scripts/python.exe src/demo_dormant_account.py --verbose
"""

from __future__ import annotations

import argparse
import io
import logging
import sys
import textwrap
import time
from pathlib import Path

# ── Path setup ─────────────────────────────────────────────────────────────
_SRC = Path(__file__).resolve().parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from dotenv import load_dotenv
load_dotenv()

from stage_b.pipeline import StageBJudge
from stage_b.schemas import (
    AnomalyDetail,
    BusinessContext,
    DataSensitivity,
    EvidencePacket,
    GatekeeperEnrichment,
    GatekeeperRouting,
    GovernanceTags,
    NodeMetadata,
    RoutingTripwires,
    RegulatoryScope,
    SandboxResult,
    SuspectNode,
    UnrecognizedValueAction,
    StageBVerdict,
)

# ===========================================================================
# Terminal formatting helpers
# ===========================================================================

# ANSI colour codes — used selectively for headers and status markers
_RESET   = "\033[0m"
_BOLD    = "\033[1m"
_DIM     = "\033[2m"
_GREEN   = "\033[92m"
_YELLOW  = "\033[93m"
_RED     = "\033[91m"
_CYAN    = "\033[96m"
_MAGENTA = "\033[95m"
_BLUE    = "\033[94m"
_WHITE   = "\033[97m"

_WIDTH = 72


def _hr(char: str = "─") -> str:
    return char * _WIDTH


def _box_top(title: str) -> str:
    inner = f"  {title}  "
    pad = _WIDTH - 2 - len(inner)
    return (
        f"╔{'═' * (_WIDTH - 2)}╗\n"
        f"║{inner}{'':>{pad}}║\n"
        f"╚{'═' * (_WIDTH - 2)}╝"
    )


def _section(title: str, colour: str = _CYAN) -> str:
    bar = "━" * _WIDTH
    return f"\n{colour}{_BOLD}{bar}\n  {title}\n{bar}{_RESET}"


def _field(label: str, value: str, indent: int = 2) -> str:
    prefix = " " * indent
    label_str = f"{_DIM}{label:<26}{_RESET}"
    return f"{prefix}{label_str}{value}"


def _wrap(text: str, indent: int = 4, width: int = _WIDTH) -> str:
    return textwrap.fill(text, width=width,
                         initial_indent=" " * indent,
                         subsequent_indent=" " * indent)


def _verdict_colour(v: str) -> str:
    mapping = {
        "CONFIRMED": _GREEN,
        "AMBIGUOUS": _YELLOW,
        "RESOLUTION_FAILED": _RED,
    }
    return mapping.get(v, _WHITE)


def _progress(msg: str) -> None:
    """Print a grey progress indicator while waiting for the model."""
    print(f"  {_DIM}⏳  {msg}…{_RESET}", flush=True)


# ===========================================================================
# Evidence Packet — Dormant Account Edge Case
# ===========================================================================

def _build_dormant_packet() -> EvidencePacket:
    """
    Scenario
    --------
    An account has been dormant (no transactions in 36+ months) in the legacy
    system. The legacy system used account_status_code = 'D' to mark it.
    The ETL node map_status_flags only mapped 'A' (Active) → True and
    'C' (Closed) → False. The 'D' (Dormant) code fell through to the
    default=True, incorrectly marking the account as active.

    A SOX precedent rule (PRECEDENT-042) explicitly mandates that
    Dormant accounts must be mapped to is_active=False.

    This is a governance and compliance failure — not a math error — which
    is why Stage A escalated it to Stage B instead of auto-resolving it.
    """
    suspect = SuspectNode(
        node_id="map_status_flags",
        role="transformation",
        execution_logic=(
            "# ETL logic for is_active mapping\n"
            "STATUS_MAP = {'A': True, 'C': False}\n"
            "is_active = STATUS_MAP.get(account_status_code, True)\n"
            "# NOTE: 'D' (Dormant) is NOT in STATUS_MAP → defaults to True\n"
            "# EXPECTED for dormant accounts: is_active = False"
        ),
        metadata=NodeMetadata(
            business_context=BusinessContext(
                intent=(
                    "Map legacy account_status_code to boolean is_active field. "
                    "Active accounts are True, closed/inactive accounts are False."
                ),
                owner_team="Core Banking Migration Team",
            ),
            governance_tags=GovernanceTags(
                data_sensitivity=DataSensitivity.HIGH,
                regulatory_scope=RegulatoryScope.SOX_COMPLIANT,
            ),
            routing_tripwires=RoutingTripwires(
                escalate_if_null=True,
                unrecognized_value_action=UnrecognizedValueAction.ROUTE_TO_STAGE_B,
            ),
        ),
    )

    sandbox_result = SandboxResult(
        node_id="map_status_flags",
        sandbox_success=True,
        sandbox_value=True,         # sandbox reproduced the ETL's True output
        sandbox_confirmed_correct_output=False,  # but ground truth expects False
        sandbox_error="",
    )

    enrichment = GatekeeperEnrichment(
        sandbox_results=[sandbox_result],
        reproduced_by_nodes=[],     # no node correctly reproduced the expected False
        ambiguity_detected=False,   # cause is clear; escalation is for governance
        tripwire_hit=True,
        tripwire_reason=(
            "Governance tripwire ROUTE_TO_STAGE_B fired: "
            "account_status_code='D' is not a declared value in STATUS_MAP. "
            "Per RoutingTripwires.unrecognized_value_action, unrecognised "
            "values must be reviewed by the AI Judge before acceptance."
        ),
        precedent_found=True,
        precedent_text=(
            "PRECEDENT-042 (Risk Committee, 2024-03-15): "
            "Accounts with legacy status_code 'D' (Dormant) MUST be mapped "
            "to is_active=False. SOX section 4.3.1 requires accurate "
            "representation of account activity for financial reporting. "
            "A previous migration (Project ATLAS, 2023) incorrectly mapped "
            "Dormant accounts as active, resulting in a $2.1M audit finding. "
            "This precedent was set to prevent recurrence."
        ),
    )

    return EvidencePacket(
        packet_id="PKT-DEMO-DORMANT-001",
        anomaly=AnomalyDetail(
            account_id="ACC-DORMANT-9921",
            column_flagged="is_active",
            expected_value=False,
            actual_value=True,
        ),
        suspect_trace=[suspect],
        routing_decision="STAGE_B",
        trace_depth=1,
        gatekeeper_enrichment=enrichment,
        gatekeeper_routing=GatekeeperRouting.STAGE_B,
        gatekeeper_reason=(
            "Governance tripwire fired on map_status_flags: "
            "unrecognised status_code='D'. SOX precedent PRECEDENT-042 exists. "
            "AI Judge must validate the remediation recommendation."
        ),
    )


# ===========================================================================
# Transcript printer
# ===========================================================================

def _print_header(packet: EvidencePacket) -> None:
    print()
    print(_BOLD + _CYAN + _box_top("AEGIS Sentinel  ·  Stage B AI Judge  ·  Live Demo") + _RESET)
    print()
    print(f"  {_BOLD}Scenario:{_RESET}  Dormant Account Edge Case")
    print(f"  {_BOLD}Purpose:{_RESET}   Watch the AI formulate a hypothesis, cross-examine")
    print(f"           itself, and calibrate its confidence — live.")
    print()
    print(_hr())
    print(f"  {_BOLD}{_WHITE}EVIDENCE PACKET{_RESET}")
    print(_hr())
    a = packet.anomaly
    e = packet.gatekeeper_enrichment
    print(_field("Packet ID",     packet.packet_id))
    print(_field("Account ID",    a.account_id))
    print(_field("Column flagged", a.column_flagged))
    print(_field("Expected value", f"{_GREEN}{a.expected_value}{_RESET}  (ground truth)"))
    print(_field("Actual value",   f"{_RED}{a.actual_value}{_RESET}   (what ETL produced — WRONG)"))
    print(_field("Tripwire hit",   f"{_RED}Yes{_RESET}  — {e.tripwire_reason[:55]}…"))
    print(_field("Precedent found", f"{_YELLOW}Yes{_RESET}"))
    print(_wrap(f"Precedent: {e.precedent_text[:160]}…"))
    print()
    print(_section("SUSPECT NODE TRACE", _MAGENTA))
    node = packet.suspect_trace[0]
    print(_field("Node ID",    node.node_id))
    print(_field("Intent",     node.metadata.business_context.intent[:60] + "…"))
    print(_field("Owner team", node.metadata.business_context.owner_team))
    print(_field("Regulatory", node.metadata.governance_tags.regulatory_scope.value))
    print()
    print(f"    {_DIM}Execution logic (the buggy code):{_RESET}")
    for line in node.execution_logic.splitlines():
        print(f"      {_CYAN}{line}{_RESET}")
    print()


def _print_step1(verdict: StageBVerdict) -> None:
    h = verdict.hypothesis
    print(_section("STEP 1 — HYPOTHESIS DRAFT", _BLUE))
    print(f"  {_DIM}The AI reads the full evidence packet and proposes a root cause.{_RESET}")
    print()
    print(_field("Proposed cause", ""))
    print(_wrap(h.proposed_cause))
    print()
    print(_field("Cited nodes",        ", ".join(h.cited_node_ids) or "—"))
    print(_field("Cited precedents",   ", ".join(h.cited_precedent_ids) or "None"))
    print(_field("Initial confidence", f"{_YELLOW}{h.initial_confidence:.1%}{_RESET}  (uncalibrated)"))
    print()
    print(f"    {_DIM}Supporting evidence:{_RESET}")
    print(_wrap(h.supporting_evidence, indent=6))
    print()
    print(f"    {_DIM}Business rule assumed violated:{_RESET}")
    print(_wrap(h.assumed_business_rule, indent=6))
    print()


def _print_step2_3(verdict: StageBVerdict) -> None:
    print(_section("STEPS 2 & 3 — VERIFICATION Q&A  (blind cross-examination)", _BLUE))
    print(f"  {_DIM}Step 2: Questions generated WITHOUT seeing the hypothesis.{_RESET}")
    print(f"  {_DIM}Step 3: Questions answered WITHOUT seeing the hypothesis.{_RESET}")
    print(f"  {_DIM}This is the \"blind\" in Chain-of-Verification.{_RESET}")
    print()
    for qa in verdict.verification_qa:
        dom_colour = {
            "business_logic": _GREEN,
            "data_lineage":   _CYAN,
            "precedent":      _YELLOW,
            "governance":     _MAGENTA,
        }.get(qa.domain, _WHITE)
        print(f"  {_BOLD}{qa.question_id}{_RESET}  [{dom_colour}{qa.domain}{_RESET}]")
        print(f"    {_DIM}Q:{_RESET} {qa.question}")
        print(f"    {_DIM}A:{_RESET} ", end="")
        if qa.answer:
            print(_wrap(qa.answer, indent=6).lstrip())
            print(f"    {_DIM}   Source: {qa.answer_source}{_RESET}")
        else:
            print(f"{_DIM}(unanswered){_RESET}")
        print()


def _print_step4(verdict: StageBVerdict) -> None:
    print(_section("STEP 4 — SELF-CONSISTENCY VOTE  (3× independent samples)", _BLUE))
    print(f"  {_DIM}Same context, three independent calls at temp=0.3.{_RESET}")
    print(f"  {_DIM}\"Does the AI agree with itself?\"{_RESET}")
    print()
    votes: dict[str, int] = {}
    for s in verdict.consistency_samples:
        vc = _verdict_colour(s.verdict.value)
        note = f"  {_DIM}↳ {s.deviation_note}{_RESET}" if s.deviation_note else ""
        print(
            f"  Sample {s.sample_index}  "
            f"{vc}{_BOLD}{s.verdict.value:<18}{_RESET}  "
            f"confidence={_YELLOW}{s.confidence:.1%}{_RESET}"
        )
        if note:
            print(note)
        votes[s.verdict.value] = votes.get(s.verdict.value, 0) + 1

    majority, count = max(votes.items(), key=lambda x: x[1])
    agreement = count / len(verdict.consistency_samples)
    vc = _verdict_colour(majority)
    print()
    print(_hr("·"))
    print(f"  {_BOLD}Majority:{_RESET}  {vc}{majority}{_RESET}  "
          f"({count}/{len(verdict.consistency_samples)} samples)")
    print(f"  {_BOLD}Agreement rate:{_RESET}  "
          f"{_GREEN if agreement == 1.0 else _YELLOW}{agreement:.1%}{_RESET}"
          f"  {'← full consensus' if agreement == 1.0 else '← some dissent'}")
    print()


def _print_step5(verdict: StageBVerdict) -> None:
    cc = verdict.calibrated_confidence
    print(_section("STEP 5 — CRITIQUE-CALIBRATION  (confidence adjustment)", _BLUE))
    print(f"  {_DIM}The AI reviews the blind Q&A and agreement rate,{_RESET}")
    print(f"  {_DIM}then adjusts its own initial confidence.{_RESET}")
    print()
    adj_colour = _GREEN if cc.critique_adjustment >= 0 else _RED
    sign = "+" if cc.critique_adjustment >= 0 else ""
    print(_field("Agreement rate",           f"{cc.agreement_rate:.1%}"))
    print(_field("Critique adjustment",      f"{adj_colour}{sign}{cc.critique_adjustment:.3f}{_RESET}"))
    print(_field("Final calibrated conf.",
                 f"{_GREEN if cc.final_calibrated_confidence >= 0.75 else _YELLOW}"
                 f"{cc.final_calibrated_confidence:.1%}{_RESET}"))
    if cc.overriding_evidence:
        print(_field("Overriding evidence", ""))
        print(_wrap(cc.overriding_evidence, indent=6))
    print()
    print(f"    {_DIM}Justification:{_RESET}")
    print(_wrap(cc.justification, indent=6))
    print()


def _print_step6(verdict: StageBVerdict) -> None:
    vc = _verdict_colour(verdict.reflection_outcome.value)
    trusted_str = f"{_GREEN}YES — machine verdict accepted{_RESET}" if verdict.trusted \
                  else f"{_RED}NO  — flagged for human review{_RESET}"

    print(_section("STEP 6 — TRUST GATE & FINAL VERDICT", _MAGENTA))
    print()
    print(_field("Final outcome",           f"{vc}{_BOLD}{verdict.reflection_outcome.value}{_RESET}"))
    print(_field("Calibrated confidence",   f"{verdict.calibrated_confidence.final_calibrated_confidence:.1%}"))
    print(_field("λ threshold (dynamic)",   f"{verdict.lambda_threshold:.1%}"
                 f"  {_DIM}(base 0.75 + 0.05 precedent bonus){_RESET}"))
    print(_field("Machine-trusted",         trusted_str))
    print(_field("Cross-tier checks made",  str(len(verdict.cross_check_results))))
    if verdict.cross_check_results:
        for cc in verdict.cross_check_results:
            agree = f"{_GREEN}✓ agrees{_RESET}" if cc.agrees else f"{_YELLOW}✗ disagrees{_RESET}"
            print(f"    Tier {cc.tier} ({cc.model_id}): {cc.verdict.value}  {agree}")
    print()
    print(_hr())
    print(f"  {_BOLD}Processing notes (full audit trail):{_RESET}")
    for i, note in enumerate(verdict.processing_notes, 1):
        print(f"    {_DIM}{i:2d}.{_RESET} {note}")
    print()


def _print_footer(elapsed: float, verdict: StageBVerdict) -> None:
    vc = _verdict_colour(verdict.reflection_outcome.value)
    print(_BOLD + _CYAN + _box_top("Demo Complete") + _RESET)
    print()
    print(f"  Outcome            {vc}{_BOLD}{verdict.reflection_outcome.value}{_RESET}")
    print(f"  Final confidence   "
          f"{verdict.calibrated_confidence.final_calibrated_confidence:.1%}")
    print(f"  Trusted            "
          f"{'Yes' if verdict.trusted else 'No'}")
    print(f"  Total time         {elapsed:.1f}s  "
          f"({len(verdict.consistency_samples) + 3} LLM calls)")
    print()
    if verdict.trusted:
        print(f"  {_GREEN}✓ Machine verdict accepted — no human review required.{_RESET}")
    else:
        print(f"  {_YELLOW}⚑ Verdict sent to human review queue.{_RESET}")
    print()


# ===========================================================================
# Main
# ===========================================================================

def main(verbose: bool = False) -> None:
    # Force UTF-8 output so box-drawing/ANSI characters render on Windows terminals.
    # Wraps sys.stdout only if it is not already in UTF-8 mode.
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() not in ("utf-8", "utf8"):
        sys.stdout = io.TextIOWrapper(
            sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True
        )

    # Logging
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(level=level,
                        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
                        datefmt="%H:%M:%S")

    packet = _build_dormant_packet()
    _print_header(packet)

    print(f"  {_BOLD}Starting live pipeline…{_RESET}  "
          f"{_DIM}(this takes 1–3 min — the AI is thinking){_RESET}\n")

    judge = StageBJudge()

    # ── Step 1 ────────────────────────────────────────────────────────────
    _progress("Step 1 — Hypothesis Draft (Nemotron thinking model)")
    t_step = time.perf_counter()
    hypothesis = judge._step1_hypothesis(packet, [])
    t1 = time.perf_counter() - t_step
    print(f"  {_GREEN}✓{_RESET} Done  {_DIM}({t1:.1f}s){_RESET}\n")

    # ── Step 2 ────────────────────────────────────────────────────────────
    _progress("Step 2 — Verification Questions (blind — no hypothesis context)")
    t_step = time.perf_counter()
    questions = judge._step2_verification_questions(packet, [])
    t2 = time.perf_counter() - t_step
    print(f"  {_GREEN}✓{_RESET} Done  {_DIM}({t2:.1f}s){_RESET}\n")

    # ── Step 3 ────────────────────────────────────────────────────────────
    _progress("Step 3 — Blind Verification (answers with zero hypothesis access)")
    t_step = time.perf_counter()
    answered_qa = judge._step3_blind_verification(packet, questions, [])
    t3 = time.perf_counter() - t_step
    print(f"  {_GREEN}✓{_RESET} Done  {_DIM}({t3:.1f}s){_RESET}\n")

    # ── Step 4 ────────────────────────────────────────────────────────────
    _progress("Step 4 — Self-Consistency Sampling (3 independent votes at temp=0.3)")
    t_step = time.perf_counter()
    samples, agreement_rate = judge._step4_self_consistency(
        packet, hypothesis, answered_qa, []
    )
    t4 = time.perf_counter() - t_step
    print(f"  {_GREEN}✓{_RESET} Done  {_DIM}({t4:.1f}s){_RESET}\n")

    # ── Step 5 ────────────────────────────────────────────────────────────
    _progress("Step 5 — Critique-Calibration (model adjusts its own confidence)")
    t_step = time.perf_counter()
    calibrated = judge._step5_calibration(
        packet, hypothesis, answered_qa, agreement_rate, []
    )
    t5 = time.perf_counter() - t_step
    print(f"  {_GREEN}✓{_RESET} Done  {_DIM}({t5:.1f}s){_RESET}\n")

    # ── Step 6 ────────────────────────────────────────────────────────────
    _progress("Step 6 — Trust Gate routing decision")
    from stage_b.pipeline import _compute_lambda
    from stage_b.trust_gate import TrustGate
    from stage_b.schemas import CrossCheckResult

    lambda_threshold = _compute_lambda(packet)
    t_step = time.perf_counter()
    gate_decision, cross_check_results, final_outcome = judge._step6_trust_gate(
        packet=packet,
        hypothesis=hypothesis,
        answered_qa=answered_qa,
        samples=samples,
        calibrated=calibrated,
        lambda_threshold=lambda_threshold,
        consistency_failed=(agreement_rate == 0.0),
        processing_notes=[],
    )
    t6 = time.perf_counter() - t_step
    print(f"  {_GREEN}✓{_RESET} Done  {_DIM}({t6:.1f}s){_RESET}\n")

    # ── Assemble verdict ──────────────────────────────────────────────────
    verdict = judge._assemble_verdict(
        packet=packet,
        hypothesis=hypothesis,
        answered_qa=answered_qa,
        samples=samples,
        calibrated=calibrated,
        final_outcome=final_outcome,
        cross_check_results=cross_check_results,
        lambda_threshold=lambda_threshold,
        trusted=gate_decision.trusted,
        processing_notes=[],
    )

    total_elapsed = t1 + t2 + t3 + t4 + t5 + t6

    # ── Full transcript ───────────────────────────────────────────────────
    print("\n" + "═" * _WIDTH)
    print(f"  {_BOLD}{_WHITE}FULL REASONING TRANSCRIPT{_RESET}")
    print("═" * _WIDTH)

    _print_step1(verdict)
    _print_step2_3(verdict)
    _print_step4(verdict)
    _print_step5(verdict)
    _print_step6(verdict)
    _print_footer(total_elapsed, verdict)


# ===========================================================================
# Entry point
# ===========================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="AEGIS Sentinel — Dormant Account Edge Case Demo"
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Show all HTTP calls, token counts, and timing logs",
    )
    args = parser.parse_args()
    main(verbose=args.verbose)
