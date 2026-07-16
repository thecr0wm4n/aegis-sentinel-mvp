"""
Shared test fixtures and helpers for the AEGIS Sentinel Stage B test suite.

Provides:
    dormant_packet  — a realistic EvidencePacket for the Dormant Account edge case
    is_active_packet — a simple is_active mismatch packet (for gateway tests)
"""
from __future__ import annotations

import pytest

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
)


# ---------------------------------------------------------------------------
# Shared packet builders
# ---------------------------------------------------------------------------

def _make_dormant_packet() -> EvidencePacket:
    """
    Dormant Account edge case.

    The legacy system used account_status_code = 'D' for accounts with
    no transactions in the past 36 months. The ETL node map_status_flags
    only handled 'A' (active) and 'C' (closed), leaving 'D' unrecognised
    and defaulting to is_active = True instead of False.
    """
    node = SuspectNode(
        node_id="map_status_flags",
        role="transformation",
        execution_logic=(
            "status_map = {'A': True, 'C': False}\n"
            "is_active = status_map.get(account_status_code, True)  "
            "# BUG: 'D' falls through to default True"
        ),
        metadata=NodeMetadata(
            business_context=BusinessContext(
                intent="Map legacy account_status_code to boolean is_active field",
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
    enrichment = GatekeeperEnrichment(
        sandbox_results=[
            SandboxResult(
                node_id="map_status_flags",
                sandbox_success=True,
                sandbox_value=True,
                sandbox_confirmed_correct_output=False,
                sandbox_error="",
            )
        ],
        reproduced_by_nodes=[],
        ambiguity_detected=False,
        tripwire_hit=True,
        tripwire_reason=(
            "unrecognized_value_action=ROUTE_TO_STAGE_B triggered: "
            "account_status_code='D' is not in the declared status_map."
        ),
        precedent_found=True,
        precedent_text=(
            "PRECEDENT-042: Dormant accounts (status_code='D') must be "
            "mapped to is_active=False per SOX compliance section 4.3.1. "
            "Ruled by Risk Committee 2024-03-15."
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
        suspect_trace=[node],
        routing_decision="STAGE_B",
        trace_depth=1,
        gatekeeper_enrichment=enrichment,
        gatekeeper_routing=GatekeeperRouting.STAGE_B,
        gatekeeper_reason=(
            "Tripwire ROUTE_TO_STAGE_B fired on map_status_flags: "
            "unrecognised account_status_code='D'. SOX precedent exists."
        ),
    )


def _make_simple_packet() -> EvidencePacket:
    """Minimal valid packet for gateway unit tests."""
    node = SuspectNode(
        node_id="map_status_flags",
        role="transformation",
        execution_logic="is_active = status_map.get(status_code, False)",
        metadata=NodeMetadata(
            business_context=BusinessContext(
                intent="Map status flags",
                owner_team="Engineering",
            ),
            governance_tags=GovernanceTags(
                data_sensitivity=DataSensitivity.LOW,
                regulatory_scope=RegulatoryScope.NONE,
            ),
            routing_tripwires=RoutingTripwires(
                escalate_if_null=False,
                unrecognized_value_action=UnrecognizedValueAction.ALLOW,
            ),
        ),
    )
    enrichment = GatekeeperEnrichment(
        sandbox_results=[
            SandboxResult(
                node_id="map_status_flags",
                sandbox_success=True,
                sandbox_value=False,
                sandbox_confirmed_correct_output=False,
                sandbox_error="",
            )
        ],
        reproduced_by_nodes=[],
        ambiguity_detected=False,
        tripwire_hit=False,
        tripwire_reason="",
        precedent_found=False,
        precedent_text="",
    )
    return EvidencePacket(
        packet_id="PKT-TEST-001",
        anomaly=AnomalyDetail(
            account_id="ACC-TEST-001",
            column_flagged="is_active",
            expected_value=False,
            actual_value=True,
        ),
        suspect_trace=[node],
        routing_decision="STAGE_B",
        trace_depth=1,
        gatekeeper_enrichment=enrichment,
        gatekeeper_routing=GatekeeperRouting.STAGE_B,
        gatekeeper_reason="Test packet",
    )


# ---------------------------------------------------------------------------
# pytest fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def dormant_packet() -> EvidencePacket:
    return _make_dormant_packet()


@pytest.fixture
def simple_packet() -> EvidencePacket:
    return _make_simple_packet()
