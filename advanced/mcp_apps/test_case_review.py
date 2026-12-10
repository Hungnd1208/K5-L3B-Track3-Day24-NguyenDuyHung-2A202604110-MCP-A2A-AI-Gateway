"""In-process client tests: pytest advanced/mcp_apps -q"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

sys.path.insert(0, str(Path(__file__).parent))
from case_review import UI_URI, build_server  # noqa: E402

CASE = "CASE_001"
LINKED, UNLINKED, OTHER_CASE = ("ev_TEST_" + letter * 24 for letter in "abc")


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    output = {
        "case_id": CASE,
        "assessment": {"primary_issue": "duplicate_charge", "case_status": "action_required",
                       "confidence": 0.95},
        "root_cause_analysis": {"ranked_causes": [], "responsible_parties": [
            {"party_type": "payment_provider", "party_id": None}]},
        "evidence_refs": [LINKED, UNLINKED, OTHER_CASE],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 10.5,
                                 "refund_lines": []},
    }

    def event(case_id: str, kind: str, **extra: Any) -> str:
        return json.dumps({"case_id": case_id, "event_type": kind, "actor": "payment-agent",
                           "occurred_at": "2026-12-10T10:00:00Z", **extra})

    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / f"{CASE}.json").write_text(json.dumps(output), encoding="utf-8")
    (tmp_path / "traces").mkdir()
    (tmp_path / "traces" / "trace.jsonl").write_text("\n".join([
        event(CASE, "tool_result_consumed", tool_name="get_payments", evidence_refs=[LINKED]),
        # Naming a ref while verifying is not the same as an agent consuming it.
        event(CASE, "verification_completed", evidence_refs=[LINKED, UNLINKED]),
        event("CASE_002", "tool_result_consumed", evidence_refs=[OTHER_CASE]),
    ]), encoding="utf-8")
    (tmp_path / "secrets.json").write_text('{"secret": "do-not-read"}', encoding="utf-8")
    return tmp_path


def call(root: Path, tool: str, **arguments: str) -> Any:
    async def scenario() -> Any:
        async with Client(build_server(root)) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(scenario())


def test_tools_advertise_ui_and_visibility(root: Path) -> None:
    async def scenario() -> None:
        async with Client(build_server(root)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert set(tools) == {"review_case", "flag_case", "list_cases", "list_flagged"}
            assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
            assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]

    asyncio.run(scenario())


def test_ui_resource_is_self_contained_html(root: Path) -> None:
    async def scenario() -> None:
        async with Client(build_server(root)) as client:
            content = (await client.read_resource(UI_URI)).contents[0]
            assert content.mime_type == "text/html;profile=mcp-app"
            assert "event.source !== window.parent" in content.text
            assert "http://" not in content.text and "https://" not in content.text
            assert ".innerHTML" not in content.text

    asyncio.run(scenario())


def test_review_case_links_evidence_to_agents(root: Path) -> None:
    result = call(root, "review_case", case_id=CASE)
    evidence = {e["evidence_ref"]: e for e in result.structured_content["evidence"]}
    assert evidence[LINKED]["consumed_by"] == [
        {"actor": "payment-agent", "tool_name": "get_payments"}]
    assert not evidence[UNLINKED]["linked"]
    assert not evidence[OTHER_CASE]["linked"]  # consumed, but by another case
    assert len(result.structured_content["timeline"]) == 2
    # Hosts without MCP Apps still get a useful answer.
    assert "duplicate_charge" in result.content[0].text
    assert "2 not linked" in result.content[0].text


@pytest.mark.parametrize("case_id", ["../secrets", "..\\secrets", "secrets", "", "CASE_404"])
@pytest.mark.parametrize("tool", ["review_case", "flag_case"])
def test_bad_case_id_is_refused(root: Path, tool: str, case_id: str) -> None:
    extra = {"reason_code": "SOURCE_CONFLICT"} if tool == "flag_case" else {}
    result = call(root, tool, case_id=case_id, **extra)
    assert result.is_error
    assert "do-not-read" not in result.content[0].text
    assert not (root / "review").exists()


def test_flag_case_is_idempotent_and_never_edits_outputs(root: Path) -> None:
    path = root / "outputs" / f"{CASE}.json"
    before = path.read_bytes()
    first = call(root, "flag_case", case_id=CASE, reason_code="SOURCE_CONFLICT")
    again = call(root, "flag_case", case_id=CASE, reason_code="SOURCE_CONFLICT")
    assert first.structured_content["created"] is True
    assert again.structured_content["created"] is False
    assert len((root / "review" / "flags.jsonl").read_text().splitlines()) == 1
    call(root, "flag_case", case_id=CASE, reason_code="REFUND_AMOUNT_CHECK")
    flagged = call(root, "list_flagged").structured_content["flags"]
    assert [f["reason_code"] for f in flagged] == ["SOURCE_CONFLICT", "REFUND_AMOUNT_CHECK"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("reason", ["", "lower_case", "AB", "BAD REASON", "OK_CODE\n"])
def test_bad_reason_code_is_refused(root: Path, reason: str) -> None:
    assert call(root, "flag_case", case_id=CASE, reason_code=reason).is_error
    assert not (root / "review").exists()


def test_list_cases(root: Path) -> None:
    result = call(root, "list_cases")
    assert [c["case_id"] for c in result.structured_content["cases"]] == [CASE]
    assert "10.50 BRL" in result.content[0].text
