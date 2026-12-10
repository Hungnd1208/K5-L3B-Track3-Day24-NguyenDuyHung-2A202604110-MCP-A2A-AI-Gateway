"""Protocol tests against the mock evidence server, in-process: pytest advanced/ag_ui_app -q"""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import RunAgentInput
from mcp import Client

from evidence_mock.server import EvidenceService, build_server
from evidence_mock.world import WORLD_VERSION, World
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import EvidenceGateway
from student_agent.resilience import RetryPolicy
from student_agent.workflow import solve_case

sys.path.insert(0, str(Path(__file__).parent))
from app import build_app  # noqa: E402
from backend import Backend  # noqa: E402

CONTRACTS = Contracts(Path(__file__).resolve().parents[2] / "contracts" / "schemas")
CASE = "TEST_CASE_001"
WORLD = {
    "world_version": WORLD_VERSION,
    "orders": {"o1": {"order_id": "o1", "customer_id": "c1", "order_status": "canceled"}},
    "payments": {"o1": [{"payment_reference": "pay1", "authorization_id": "a1",
                         "status": "captured",
                         "payment_value": 12.5, "captured_at": "2018-01-01 10:00:00"}]},
    "policies": {"refund": {"canceled_or_unavailable_after_payment": "refund the full amount"}},
    "case_scopes": {CASE: {"order_ids": ["o1"]}},
    **{t: {} for t in ("items", "shipments", "refunds", "sellers", "customers", "products")},
}
CASES = {CASE: {"case_id": CASE, "received_at": "2018-01-05T00:00:00Z",
                "referenced_order_ids": ["o1"], "customer_message": "Order o1 was canceled."}}


class Flaky:
    """Fails the first `failures` calls like the real server does with --fault-rate."""

    def __init__(self, inner: Any, failures: int) -> None:
        self.inner, self.failures = inner, failures

    async def list_tools(self) -> list[str]:
        return await self.inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **args: str) -> dict[str, Any]:
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("503 service unavailable, try again")
        return await self.inner.call(tool_name, case_id=case_id, **args)


def make(tmp_path: Path, solver: Any = solve_case, failures: int = 0) -> Backend:
    @asynccontextmanager
    async def connect():
        async with Client(build_server(EvidenceService(World(WORLD), None))) as client:
            yield Flaky(EvidenceGateway(client, CONTRACTS), failures)

    return Backend(cases=CASES, solver=solver, connect=connect, contracts=CONTRACTS,
                   trace_path=tmp_path / "agui-trace.jsonl",
                   policy=RetryPolicy(base_delay=0.001, max_delay=0.001))


def request(text: str, thread: str = "t1") -> RunAgentInput:
    return RunAgentInput.model_validate({
        "threadId": thread, "runId": "r1", "state": {}, "tools": [], "context": [],
        "forwardedProps": {}, "messages": [{"id": "m1", "role": "user", "content": text}]})


def ask(backend: Backend, text: str, thread: str = "t1") -> list[dict[str, Any]]:
    async def scenario() -> list[dict[str, Any]]:
        return [e.model_dump(mode="json", by_alias=True, exclude_none=True)
                async for e in backend.run(request(text, thread))]

    events = asyncio.run(scenario())
    check_order(events)
    return events


def check_order(events: list[dict[str, Any]]) -> None:
    """Every ordering rule of the exercise."""
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED" and types.count("RUN_STARTED") == 1
    ends = [t for t in types if t in ("RUN_FINISHED", "RUN_ERROR")]
    assert len(ends) == 1 and types[-1] == ends[0]
    steps: list[str] = []
    tools: dict[str, list[str]] = {}
    texts: dict[str, list[str]] = {}
    for event in events:
        kind = event["type"]
        if kind == "STEP_STARTED":
            assert event["stepName"] not in steps
            steps.append(event["stepName"])
        elif kind == "STEP_FINISHED":
            steps.remove(event["stepName"])  # fails when it was never started
        elif kind.startswith("TOOL_CALL_"):
            tools.setdefault(event["toolCallId"], []).append(kind.removeprefix("TOOL_CALL_"))
        elif kind.startswith("TEXT_MESSAGE_"):
            texts.setdefault(event["messageId"], []).append(kind.removeprefix("TEXT_MESSAGE_"))
    assert all(seq == ["START", "ARGS", "END", "RESULT"] for seq in tools.values())
    for seq in texts.values():
        assert seq[0] == "START" and seq[-1] == "END" and set(seq[1:-1]) == {"CONTENT"}
    if ends == ["RUN_FINISHED"]:
        assert not steps


def final_state(events: list[dict[str, Any]]) -> dict[str, Any]:
    state: Any = None
    for event in events:
        if event["type"] == "STATE_SNAPSHOT":
            state = json.loads(json.dumps(event["snapshot"]))
        elif event["type"] == "STATE_DELTA":
            for op in event["delta"]:
                *parents, last = op["path"].strip("/").split("/")
                target = state
                for key in parents:
                    target = target[key]
                if last == "-":
                    target.append(op["value"])
                else:
                    assert op["op"] == "add" or last in target
                    target[last] = op.get("value")
    return state


def text_of(events: list[dict[str, Any]]) -> str:
    return "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")


def test_investigation_follows_protocol_and_rebuilds_state(tmp_path: Path) -> None:
    events = ask(make(tmp_path), CASE)
    assert events[-1]["type"] == "RUN_FINISHED"
    state = final_state(events)
    assert state["status"] == "done"
    assert state["output"]["case_id"] == CASE
    assert state["output"]["assessment"]["primary_issue"] == "canceled_order_paid"
    assert {"case_received", "task_assigned", "handoff", "verification_completed",
            "case_finalized"} <= {t["event_type"] for t in state["timeline"]}
    assert "12.50 BRL" in text_of(events)
    # The demo trace has its own file and the same events as the UI.
    lines = (tmp_path / "agui-trace.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(state["timeline"])


def test_tool_results_carry_a_summary_not_the_data(tmp_path: Path) -> None:
    results = [json.loads(e["content"]) for e in ask(make(tmp_path), CASE)
               if e["type"] == "TOOL_CALL_RESULT"]
    assert len(results) == 4
    assert all(set(r) == {"evidence_ref", "domain", "found"} for r in results)


def test_follow_up_is_answered_from_the_output_of_the_thread(tmp_path: Path) -> None:
    backend = make(tmp_path)
    ask(backend, CASE)
    for question, expected in (("Hoàn bao nhiêu?", "12.50 BRL"),
                               ("Ai chịu trách nhiệm?", "platform"),
                               ("bằng chứng nào?", "ev_MOCK_"),
                               (f"{CASE} hoan bao nhieu", "12.50 BRL")):
        events = ask(backend, question)
        assert expected in text_of(events)
        assert not [e for e in events if e["type"].startswith("TOOL_CALL")]
    assert "điều tra một case trước" in text_of(ask(backend, "Hoàn bao nhiêu?", thread="t2"))


@pytest.mark.parametrize("error", [NotImplementedError("write solve_case"), KeyError("boom")])
def test_solver_error_ends_with_run_error(tmp_path: Path, error: Exception) -> None:
    async def broken(case: Any, gateway: Any, trace: Any) -> Any:
        trace.emit(case_id=CASE, event_type="task_assigned", actor="coordinator", target="x")
        raise error

    events = ask(make(tmp_path, broken), CASE)
    assert events[-1]["type"] == "RUN_ERROR"
    assert type(error).__name__ in events[-1]["message"]
    assert final_state(events)["status"] == "error"


def test_retry_is_visible_and_the_run_completes(tmp_path: Path) -> None:
    events = ask(make(tmp_path, failures=2), CASE)
    state = final_state(events)
    assert state["status"] == "done" and state["output"]["evidence_refs"]
    first_call = next(e["toolCallId"] for e in events if e["type"] == "TOOL_CALL_START")
    assert [(a["tool_call_id"], a["kind"]) for a in state["failed_attempts"]] == [
        (first_call, "transient")] * 2


def test_exhausted_retries_become_the_fallback_output(tmp_path: Path) -> None:
    events = ask(make(tmp_path, failures=3), CASE)
    assert events[-1]["type"] == "RUN_FINISHED"
    assert final_state(events)["output"]["assessment"]["primary_issue"] == "insufficient_evidence"


def test_closing_the_stream_cancels_the_solver(tmp_path: Path) -> None:
    async def scenario() -> None:
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def slow(case: Any, gateway: Any, trace: Any) -> Any:
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        events = make(tmp_path, slow).run(request(CASE))
        async for event in events:
            if event.type == "STATE_SNAPSHOT":
                await started.wait()
                break
        await events.aclose()
        await asyncio.wait_for(cancelled.wait(), timeout=2)

    asyncio.run(scenario())


def test_demo_refuses_the_submitted_trace_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="submitted trace"):
        Backend(cases={}, solver=solve_case, connect=None, contracts=CONTRACTS,  # type: ignore[arg-type]
                trace_path=tmp_path / "trace.jsonl")


def test_http_endpoint_streams_sse(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    client = TestClient(build_app(make(tmp_path)))
    body = request(CASE).model_dump_json(by_alias=True, exclude_none=True)
    response = client.post("/agent", content=body, headers={"content-type": "application/json"})
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [json.loads(b.removeprefix("data: ")) for b in response.text.split("\n\n") if b]
    check_order(events)
    assert client.post("/agent", content=body,
                       headers={"content-type": "text/plain"}).status_code == 415
    assert client.post("/agent", json={"threadId": "t"}).status_code == 422
    assert client.get("/api/cases").json() == [CASE]
    assert "innerHTML" not in client.get("/").text
