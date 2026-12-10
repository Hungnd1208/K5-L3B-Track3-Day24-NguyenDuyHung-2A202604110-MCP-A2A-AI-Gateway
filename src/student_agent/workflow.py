"""Coordinator, specialist agents and verifier for one complaint.

The customer message only decides WHICH specialist looks first. The conclusion always comes
from MCP evidence plus the business policy, never from what the customer says.

Reading order: solve_case -> investigate -> the agents -> verify.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

Data = dict[str, Any]

# Least privilege: an agent can only call the tools of its own domain.
ALLOWED_TOOLS = {
    "order-agent": {"get_order", "get_order_items"},
    "payment-agent": {"get_payments"},
    "shipment-agent": {"get_shipment"},
    "refund-agent": {"get_refunds"},
    "policy-agent": {"get_policy"},
}

# First match wins. Delivery comes first because "arrived late, I want a refund of the
# shipping" is a delivery complaint, not a question about an existing refund.
CLAIM_PATTERNS = (
    ("delivery", r"\blate\b|promised date|never received"),
    ("refund", r"received my refund|where is the refund"),
    ("payment", r"charge|payment|amount|paid"),
)

CONFIDENT = 0.95
CONFLICTING_SOURCES = 0.9  # two sources disagree, but the policy says which one to trust
OVERDUE_REFUND = 0.6
INSUFFICIENT = 0.4


class CannotConclude(Exception):
    """The evidence does not support any conclusion; the message is the cause code."""


@dataclass
class Finding:
    """What the coordinator concluded, before it is written as the output schema."""

    issue: str
    cause: str
    status: str  # action_required | no_action | needs_investigation
    actions: list[str]
    cite: list[str]  # keys of Desk.refs that support the conclusion
    confidence: float = CONFIDENT
    parties: list[tuple[str, str | None]] = field(default_factory=list)  # (type, id)
    refund_lines: list[tuple[str, float, str]] = field(default_factory=list)  # reason, BRL, id
    item_ids: list[str] = field(default_factory=list)
    seller_ids: list[str] = field(default_factory=list)
    payment_references: list[str] = field(default_factory=list)
    shipment_ids: list[str] = field(default_factory=list)
    conflicts: list[Data] = field(default_factory=list)


class Desk:
    """Shared workspace of ONE case: talks to the gateway, writes the trace, keeps the refs."""

    def __init__(self, case: Data, gateway: ResilientGateway, trace: TraceWriter) -> None:
        self.case = case
        self.case_id: str = case["case_id"]
        self._gateway = gateway
        self._trace = trace
        self.refs: dict[str, str] = {}  # tool name or policy topic -> evidence_ref
        self.data: dict[str, Data] = {}  # same keys -> data

    def emit(self, event_type: str, actor: str, **fields: Any) -> None:
        self._trace.emit(case_id=self.case_id, event_type=event_type, actor=actor, **fields)

    def assign(self, agent: str, code: str) -> None:
        self.emit("task_assigned", "coordinator", target=agent, decision_code=code)

    def handoff(self, agent: str, code: str) -> None:
        self.emit("handoff", agent, target="coordinator", decision_code=code)

    async def fetch(self, agent: str, tool: str, **args: str) -> Data:
        """Call a tool. GatewayError is not caught: the CLI turns it into a counted fallback."""
        if tool not in ALLOWED_TOOLS[agent]:
            raise PermissionError(f"{agent} may not call {tool}")
        evidence = await self._gateway.call(tool, case_id=self.case_id, **args)
        key = args.get("topic", tool)
        self.refs[key] = evidence["evidence_ref"]
        self.data[key] = evidence["data"]
        self.emit("tool_result_consumed", agent, tool_name=tool,
                  evidence_refs=[evidence["evidence_ref"]])
        return evidence["data"]


# --- specialist agents -------------------------------------------------------------------
async def order_agent(desk: Desk, order_id: str) -> Data:
    desk.assign("order-agent", "LOOKUP_ORDER")
    order = await desk.fetch("order-agent", "get_order", order_id=order_id)
    found = order.get("found", True)  # only a missing order carries found=false
    desk.handoff("order-agent", "ORDER_FOUND" if found else "ORDER_NOT_FOUND")
    if not found:
        raise CannotConclude("ORDER_NOT_FOUND")
    return order


async def items_agent(desk: Desk, order_id: str) -> list[Data]:
    """Second task of the order agent: items, sellers and shipping limits."""
    desk.assign("order-agent", "LOOKUP_ITEMS")
    data = await desk.fetch("order-agent", "get_order_items", order_id=order_id)
    desk.handoff("order-agent", "ITEMS_FOUND" if data["items"] else "NO_ITEMS")
    return data["items"]


async def payment_agent(desk: Desk, order_id: str) -> list[Data]:
    """Return the captured payments, oldest first."""
    desk.assign("payment-agent", "CHECK_PAYMENTS")
    data = await desk.fetch("payment-agent", "get_payments", order_id=order_id)
    captures = [p for p in data["payments"] if p["status"] == "captured"]
    desk.handoff("payment-agent", "PAYMENT_CAPTURED" if captures else "NO_CAPTURE")
    return sorted(captures, key=lambda p: p["captured_at"])


async def shipment_agent(desk: Desk, order_id: str) -> Data:
    desk.assign("shipment-agent", "CHECK_DELIVERY")
    shipment = await desk.fetch("shipment-agent", "get_shipment", order_id=order_id)
    delivered = bool(shipment.get("delivered_at"))
    desk.handoff("shipment-agent", "DELIVERED" if delivered else "NO_DELIVERY_RECORD")
    if not delivered:
        raise CannotConclude("NO_DELIVERY_RECORD")
    return shipment


async def refund_agent(desk: Desk, order_id: str) -> Data | None:
    """Return the most recent refund of the order, if any."""
    desk.assign("refund-agent", "CHECK_REFUNDS")
    data = await desk.fetch("refund-agent", "get_refunds", order_id=order_id)
    refunds = sorted(data["refunds"], key=lambda r: r["requested_at"])
    desk.handoff("refund-agent", "REFUND_EXISTS" if refunds else "NO_REFUND")
    return refunds[-1] if refunds else None


async def policy_agent(desk: Desk, topic: str, rule: str) -> Data:
    """Read the policy and make sure the rule we are about to apply is really in it."""
    desk.assign("policy-agent", f"CHECK_POLICY_{topic.upper()}")
    policy = await desk.fetch("policy-agent", "get_policy", topic=topic)
    if rule not in policy:
        desk.handoff("policy-agent", "POLICY_RULE_MISSING")
        raise CannotConclude("POLICY_RULE_MISSING")
    desk.emit("policy_decided", "policy-agent", decision_code=rule.upper(),
              evidence_refs=[desk.refs[topic]])
    desk.handoff("policy-agent", "POLICY_APPLIED")
    return policy


# --- coordinator: one function per family of issues --------------------------------------
def classify_claim(message: str) -> str:
    for claim, pattern in CLAIM_PATTERNS:
        if re.search(pattern, message, re.IGNORECASE):
            return claim
    return "other"


def money(values: Any) -> float:
    return round(sum(values), 2)


def moment(value: str) -> datetime:
    """Parse a timestamp; received_at ends with Z, the source systems have no timezone."""
    return datetime.fromisoformat(value).replace(tzinfo=None)


async def investigate(desk: Desk, order_id: str) -> Finding:
    """Choose the specialists from the order status first, then from the claim."""
    order = await order_agent(desk, order_id)
    claim = classify_claim(desk.case["customer_message"])
    stopped = order["order_status"] in ("canceled", "unavailable")

    if stopped or claim == "refund":
        # Always look for an existing refund first, so the same money is not refunded twice.
        refund = await refund_agent(desk, order_id)
        if refund:
            return await existing_refund(desk, refund)
        if stopped:
            return await paid_but_stopped(desk, order_id, order["order_status"])
        raise CannotConclude("NO_REFUND_RECORD")
    if claim == "delivery":
        return await delivery(desk, order_id, order)
    if claim == "payment":
        return await payments(desk, order_id)
    raise CannotConclude("UNCLASSIFIED_CLAIM")


async def existing_refund(desk: Desk, refund: Data) -> Finding:
    """refund_failed / refund_pending."""
    cite = ["get_order", "get_refunds", "refund_sla"]
    references = [refund["payment_reference"]]
    if refund["status"] == "failed":
        await policy_agent(desk, "refund_sla", "failed_refund")
        return Finding(
            "refund_failed", "REFUND_REJECTED_BY_PROVIDER", "action_required",
            ["REISSUE_REFUND", "NOTIFY_CUSTOMER"], cite,
            parties=[("payment_provider", None)],
            refund_lines=[("FAILED_REFUND_REISSUE", refund["amount"], refund["refund_id"])],
            payment_references=references)
    if refund["status"] != "pending":
        raise CannotConclude("UNEXPECTED_REFUND_STATUS")

    policy = await policy_agent(desk, "refund_sla", "pending_within_sla")
    due = moment(refund["requested_at"]) + timedelta(days=policy["processing_days"])
    if moment(desk.case["received_at"]) > due:
        return Finding(
            "refund_pending", "REFUND_SLA_EXCEEDED", "needs_investigation",
            ["ESCALATE_TO_MANUAL_REVIEW"], cite, confidence=OVERDUE_REFUND,
            parties=[("payment_provider", None)], payment_references=references)
    return Finding("refund_pending", "REFUND_WITHIN_SLA", "no_action",
                   ["INFORM_EXPECTED_REFUND_DATE"], cite, payment_references=references)


async def paid_but_stopped(desk: Desk, order_id: str, status: str) -> Finding:
    """canceled_order_paid / unavailable_order_paid: refund everything that was captured."""
    captures = await payment_agent(desk, order_id)
    if not captures:
        raise CannotConclude("NO_CAPTURED_PAYMENT")
    items = await items_agent(desk, order_id) if status == "unavailable" else []
    await policy_agent(desk, "refund", "canceled_or_unavailable_after_payment")

    cite = ["get_order", "get_payments", "refund"]
    if status == "unavailable":
        cite.append("get_order_items")  # an empty list is evidence too
    sellers = sorted({i["seller_id"] for i in items})
    # The policy names no responsible party here. Blame a seller only when one is on record;
    # otherwise the platform, which still holds the customer's money.
    parties = [("seller", s) for s in sellers] or [("platform", None)]
    total = money(p["payment_value"] for p in captures)
    return Finding(
        f"{status}_order_paid", f"ORDER_{status.upper()}_AFTER_CAPTURE", "action_required",
        ["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"], cite, parties=parties,
        refund_lines=[(f"ORDER_{status.upper()}", total, order_id)],
        item_ids=[i["item_id"] for i in items], seller_ids=sellers,
        payment_references=[p["payment_reference"] for p in captures])


async def delivery(desk: Desk, order_id: str, order: Data) -> Finding:
    """late_delivery_seller / late_delivery_logistics / unsupported_claim."""
    shipment = await shipment_agent(desk, order_id)
    cite = ["get_order", "get_shipment", "late_delivery"]
    conflicts: list[Data] = []
    if order["order_delivered_customer_date"] != shipment["delivered_at"]:
        await policy_agent(desk, "data_sources", "delivery_date")
        cite.append("data_sources")
        conflicts.append({
            "field": "delivered_at", "sources": ["order", "shipment"],
            "selected_source": "shipment",
            "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"})
    confidence = CONFLICTING_SOURCES if conflicts else CONFIDENT
    shipment_ids = [shipment["shipment_id"]]

    # Late or not: calendar days only, with the date from the trusted source (shipment).
    delivered_on = moment(shipment["delivered_at"]).date()
    promised_on = moment(order["order_estimated_delivery_date"]).date()
    if delivered_on <= promised_on:
        await policy_agent(desk, "late_delivery", "definition")
        return Finding("unsupported_claim", "DELIVERED_ON_TIME", "no_action",
                       ["EXPLAIN_DELIVERY_RECORD"], cite, confidence=confidence,
                       shipment_ids=shipment_ids, conflicts=conflicts)

    items = await items_agent(desk, order_id)
    if not items:
        raise CannotConclude("NO_ITEMS_FOR_LATE_ORDER")
    cite.append("get_order_items")
    await policy_agent(desk, "late_delivery", "responsibility")
    freight = money(i["freight_value"] for i in items)
    # Who is responsible: exact timestamps, against the latest limit of all items.
    latest_limit = max(moment(i["shipping_limit_date"]) for i in items)
    by_seller = moment(shipment["handed_to_carrier_at"]) > latest_limit
    sellers = sorted({i["seller_id"] for i in items}) if by_seller else []
    return Finding(
        "late_delivery_seller" if by_seller else "late_delivery_logistics",
        "SELLER_LATE_HANDOVER" if by_seller else "CARRIER_TRANSIT_DELAY",
        "action_required", ["REFUND_FREIGHT", "NOTIFY_CUSTOMER"], cite, confidence=confidence,
        parties=([("seller", s) for s in sellers] if by_seller
                 else [("logistics_provider", shipment["carrier_id"])]),
        refund_lines=[("LATE_DELIVERY_FREIGHT", freight, order_id)] if freight else [],
        item_ids=[i["item_id"] for i in items], seller_ids=sellers,
        shipment_ids=shipment_ids, conflicts=conflicts)


async def payments(desk: Desk, order_id: str) -> Finding:
    """duplicate_charge / payment_mismatch / valid_split_payment / unsupported_claim."""
    captures = await payment_agent(desk, order_id)
    if not captures:
        raise CannotConclude("NO_CAPTURED_PAYMENT")

    # 1. Duplicate: same authorization AND same amount. Captures are sorted by time, so the
    #    first one is the legitimate charge and the later ones are refunded.
    seen: dict[tuple[str, float], Data] = {}
    duplicates: list[Data] = []
    involved: list[str] = []
    for capture in captures:
        key = (capture["authorization_id"], capture["payment_value"])
        if key in seen:
            duplicates.append(capture)
            involved += [seen[key]["payment_reference"], capture["payment_reference"]]
        else:
            seen[key] = capture
    if duplicates:
        await policy_agent(desk, "payments", "duplicate_capture")
        return Finding(
            "duplicate_charge", "DUPLICATE_CAPTURE", "action_required",
            ["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
            ["get_order", "get_payments", "payments"], parties=[("payment_provider", None)],
            refund_lines=[("DUPLICATE_CAPTURE", d["payment_value"], d["payment_reference"])
                          for d in duplicates],
            payment_references=list(dict.fromkeys(involved)))

    # 2. Compare what was captured with what the order costs.
    items = await items_agent(desk, order_id)
    if not items:
        raise CannotConclude("NO_ITEMS_TO_COMPARE")
    paid = money(p["payment_value"] for p in captures)
    owed = money(i["price"] + i["freight_value"] for i in items)
    excess = round(paid - owed, 2)
    cite = ["get_order", "get_payments", "get_order_items", "payments"]
    references = [p["payment_reference"] for p in captures]
    if excess > 0:
        await policy_agent(desk, "payments", "overcharge")
        entity = references[0] if len(references) == 1 else order_id
        return Finding(
            "payment_mismatch", "CAPTURED_ABOVE_ORDER_TOTAL", "action_required",
            ["REFUND_OVERCHARGE", "NOTIFY_CUSTOMER"], cite,
            parties=[("payment_provider", None)],
            refund_lines=[("OVERCHARGE", excess, entity)], payment_references=references)
    await policy_agent(desk, "payments", "split_payment")
    if excess < 0:
        raise CannotConclude("CAPTURED_BELOW_ORDER_TOTAL")
    if len(captures) > 1:
        return Finding("valid_split_payment", "SPLIT_PAYMENT_MATCHES_TOTAL", "no_action",
                       ["EXPLAIN_SPLIT_PAYMENT"], cite, payment_references=references)
    return Finding("unsupported_claim", "SINGLE_CAPTURE_MATCHES_TOTAL", "no_action",
                   ["EXPLAIN_PAYMENT_RECORD"], cite, payment_references=references)


def insufficient(desk: Desk, cause: str) -> Finding:
    """No guess and no money: cite what was received and ask a human to look."""
    return Finding("insufficient_evidence", cause, "needs_investigation",
                   ["ESCALATE_TO_MANUAL_REVIEW"], list(desk.refs), confidence=INSUFFICIENT,
                   parties=[("unknown", None)])


def build_output(desk: Desk, order_id: str | None, finding: Finding) -> Data:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": desk.case_id,
        "assessment": {"primary_issue": finding.issue, "case_status": finding.status,
                       "confidence": finding.confidence},
        "affected_entities": {
            "order_ids": [order_id] if order_id else [],
            "item_ids": finding.item_ids,
            "seller_ids": finding.seller_ids,
            "payment_references": finding.payment_references,
            "shipment_ids": finding.shipment_ids,
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": finding.cause, "rank": 1}],
            "responsible_parties": [{"party_type": kind, "party_id": party_id}
                                    for kind, party_id in finding.parties],
        },
        "evidence_refs": [desk.refs[key] for key in finding.cite],
        "data_conflicts": finding.conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": money(amount for _, amount, _ in finding.refund_lines),
            "refund_lines": [{"reason_code": reason, "amount_brl": amount, "entity_id": entity}
                             for reason, amount, entity in finding.refund_lines],
        },
        "resolution_actions": finding.actions,
    }


# --- verifier ----------------------------------------------------------------------------
def strings_in(value: Any) -> set[str]:
    """Every string value inside the evidence, at any depth."""
    if isinstance(value, dict):
        return set().union(*(strings_in(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(strings_in(v) for v in value))
    return {value} if isinstance(value, str) else set()


def verify(desk: Desk, output: Data) -> str:
    """Return PASS or the code of the first broken invariant. Calls no tool."""
    assessment = output["assessment"]
    money_part = output["financial_resolution"]
    refund, lines = money_part["recommended_refund_brl"], money_part["refund_lines"]
    parties = output["root_cause_analysis"]["responsible_parties"]
    entities = output["affected_entities"]
    refs = output["evidence_refs"]

    if money(line["amount_brl"] for line in lines) != refund:
        return "REFUND_TOTAL_MISMATCH"
    if assessment["case_status"] != "action_required" and refund > 0:
        return "REFUND_WITHOUT_ACTION_STATUS"
    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        return "ACTION_MISSING"
    if not set(refs) <= set(desk.refs.values()):
        return "UNKNOWN_EVIDENCE_REF"
    if assessment["primary_issue"] != "insufficient_evidence" and not refs:
        return "CONCLUSION_WITHOUT_EVIDENCE"
    # Every id we name must have been seen in the evidence of this case.
    named = {i for ids in entities.values() for i in ids}
    named |= {line["entity_id"] for line in lines}
    named |= {p["party_id"] for p in parties if p["party_id"]}
    if not named <= strings_in(desk.data):
        return "ENTITY_NOT_IN_EVIDENCE"
    blamed = {p["party_id"] for p in parties if p["party_type"] == "seller"}
    if not blamed <= set(entities["seller_ids"]):
        return "SELLER_NOT_AFFECTED"
    if assessment["primary_issue"] == "insufficient_evidence" and (
            refund or assessment["confidence"] > 0.5):
        return "OVERCONFIDENT_WITHOUT_EVIDENCE"
    return "PASS"


# --- entry point -------------------------------------------------------------------------
async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    desk = Desk(case, gateway, trace)
    order_id = next(iter(case["referenced_order_ids"]), None)
    try:
        if order_id is None:
            raise CannotConclude("NO_ORDER_REFERENCED")
        finding = await investigate(desk, order_id)
    except CannotConclude as reason:
        finding = insufficient(desk, str(reason))
    output = build_output(desk, order_id, finding)

    desk.assign("verifier", "VERIFY_DRAFT")
    verdict = verify(desk, output)
    if verdict != "PASS":  # downgrade the conclusion instead of patching the numbers
        output = build_output(desk, order_id, insufficient(desk, verdict))
    desk.emit("verification_completed", "verifier", target="coordinator",
              decision_code=verdict, evidence_refs=output["evidence_refs"])
    return output
