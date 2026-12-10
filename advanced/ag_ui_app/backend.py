"""AG-UI backend: streams one investigation (or one chat answer) as protocol events.

solve_case is NOT modified. It runs with wrapped objects that forward every call and also
put AG-UI events into a queue; run() reads that queue.

    solve_case -> ObservingGateway -> ResilientGateway -> AttemptObserver -> MCP server
               -> ObservingTrace   -> TraceWriter (its own file, never the submitted trace)
"""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.contracts import Contracts
from student_agent.fallback import emit_fallback_trace, insufficient_evidence_output
from student_agent.resilience import (
    EvidenceSource,
    GatewayError,
    ResilientGateway,
    RetryPolicy,
    ToolOutcome,
    classify,
    idempotency_key,
)
from student_agent.trace import TraceWriter

Data = dict[str, Any]
Put = Callable[[BaseEvent], None]
Solver = Callable[[Data, Any, Any], Awaitable[Data]]

MAX_THREADS = 100
TIMELINE_FIELDS = ("occurred_at", "event_type", "actor", "target", "decision_code", "tool_name")
current_call: ContextVar[str] = ContextVar("current_call", default="")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def patch(op: str, path: str, value: Any) -> StateDeltaEvent:
    return StateDeltaEvent(delta=[{"op": op, "path": path, "value": value}])


# --- observers: forward the call, then report it -----------------------------------------
class AttemptObserver:
    """Sits UNDER ResilientGateway, so it sees every failed attempt, also the retried ones."""

    def __init__(self, inner: EvidenceSource, put: Put) -> None:
        self._inner, self._put = inner, put

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **args: str) -> Data:
        try:
            return await self._inner.call(tool_name, case_id=case_id, **args)
        except Exception as exc:
            self._put(patch("add", "/failed_attempts/-", {
                "tool_call_id": current_call.get(), "tool_name": tool_name,
                "kind": str(classify(exc) or "bug")}))
            raise


class ObservingGateway:
    """Same interface as ResilientGateway; one logical call = one toolCallId."""

    def __init__(self, inner: ResilientGateway, put: Put) -> None:
        self._inner, self._put = inner, put

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **args: str) -> Data:
        call_id = new_id("call")
        self._put(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        self._put(ToolCallArgsEvent(tool_call_id=call_id,
                                    delta=json.dumps({"case_id": case_id, **args})))
        self._put(ToolCallEndEvent(tool_call_id=call_id))
        token = current_call.set(call_id)
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **args)
        except GatewayError as exc:
            self._result(call_id, {"error": str(exc.kind), "attempts": exc.attempts})
            raise
        finally:
            current_call.reset(token)
        # A summary only: the full evidence (customer and payment data) stays on the server.
        data = evidence["data"]
        found = data.get("found", True) if isinstance(data, dict) else True
        self._result(call_id, {"evidence_ref": evidence["evidence_ref"],
                               "domain": evidence["domain"], "found": found})
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **args: str) -> ToolOutcome:
        key = idempotency_key(case_id, tool_name, args)
        try:
            evidence = await self.call(tool_name, case_id=case_id, **args)
        except GatewayError as exc:
            return ToolOutcome(False, None, exc.kind, str(exc), key)
        return ToolOutcome(True, evidence, None, None, key)

    def _result(self, call_id: str, summary: Data) -> None:
        self._put(ToolCallResultEvent(message_id=new_id("msg"), tool_call_id=call_id,
                                      content=json.dumps(summary)))


class ObservingTrace:
    """Writes the trace as before, then mirrors it as STEP_* and STATE_DELTA."""

    def __init__(self, inner: TraceWriter, put: Put) -> None:
        self._inner, self._put = inner, put
        self._open: dict[str, str] = {}  # agent -> name of its open step

    def emit(self, **fields: Any) -> Data:
        event = self._inner.emit(**fields)
        kind, actor = event["event_type"], event["actor"]
        if kind == "task_assigned":
            agent = event.get("target") or "agent"
            self._finish(agent)  # one open step per agent
            self._open[agent] = f"{agent}:{event.get('decision_code') or 'TASK'}"
            self._put(StepStartedEvent(step_name=self._open[agent]))
        self._put(patch("add", "/timeline/-", {k: event.get(k) for k in TIMELINE_FIELDS}))
        if kind == "handoff":
            self._finish(actor)
        elif kind in ("verification_completed", "case_finalized"):
            for agent in list(self._open):  # a fallback ends steps that had no handoff
                self._finish(agent)
        return event

    def _finish(self, agent: str) -> None:
        name = self._open.pop(agent, None)
        if name:
            self._put(StepFinishedEvent(step_name=name))


# --- chat: answers come from the finished output only, by rules ---------------------------
def plain(text: str) -> str:
    """Lower case without Vietnamese accents, so 'hoàn' and 'hoan' both match."""
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c))


def summary(output: Data) -> str:
    a = output["assessment"]
    refund = output["financial_resolution"]["recommended_refund_brl"]
    return (f"{output['case_id']}: {a['primary_issue']} ({a['case_status']}), "
            f"confidence {a['confidence']}, đề xuất hoàn {refund:.2f} BRL.")


def answer(question: str, output: Data) -> str:
    q = plain(question)
    money = output["financial_resolution"]
    if re.search(r"trach nhiem|\bai\b|responsib|\bwho\b", q):
        parties = output["root_cause_analysis"]["responsible_parties"]
        names = [p["party_type"] + (f" ({p['party_id']})" if p["party_id"] else "")
                 for p in parties]
        return ("Bên chịu trách nhiệm: " + ", ".join(names) + "." if names
                else "Kết luận không quy trách nhiệm cho bên nào.")
    if re.search(r"bang chung|evidence|\brefs?\b", q):
        refs = output["evidence_refs"]
        return (f"Kết luận dựa trên {len(refs)} evidence: " + ", ".join(refs) + "." if refs
                else "Output không trích evidence nào.")
    if re.search(r"xung dot|mau thuan|conflict", q):
        found = [f"{c['field']} lệch giữa {', '.join(c['sources'])}; chọn "
                 f"{c['selected_source'] or 'chưa chọn'}" for c in output["data_conflicts"]]
        return "; ".join(found) + "." if found else "Không ghi nhận xung đột nguồn dữ liệu."
    if re.search(r"hoan|refund|\btien\b|bao nhieu", q):
        lines = [f"{x['amount_brl']:.2f} BRL ({x['reason_code']})" for x in money["refund_lines"]]
        return (f"Đề xuất hoàn {money['recommended_refund_brl']:.2f} BRL"
                + (": " + ", ".join(lines) if lines else "") + ".")
    if re.search(r"hanh dong|lam gi|tiep theo|action", q):
        return "Hành động đề xuất: " + (", ".join(output["resolution_actions"]) or "không có") + "."
    if re.search(r"ket luan|van de|vi sao|tai sao|nguyen nhan|confidence|chac chan|why", q):
        causes = output["root_cause_analysis"]["ranked_causes"]
        return summary(output) + " Nguyên nhân: " + ", ".join(c["cause_code"] for c in causes) + "."
    return ("Tôi chỉ trả lời được từ output của case này: số tiền hoàn, bên chịu trách nhiệm, "
            "bằng chứng, xung đột nguồn, hành động đề xuất và kết luận.")


# --- one run ------------------------------------------------------------------------------
def leaf(exc: BaseException) -> BaseException:
    """The real error inside the exception groups the MCP client raises."""
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return exc


class Backend:
    def __init__(
        self, *, cases: dict[str, Data], solver: Solver,
        connect: Callable[[], AbstractAsyncContextManager[EvidenceSource]],
        contracts: Contracts, trace_path: Path, policy: RetryPolicy | None = None,
    ) -> None:
        if trace_path.name == "trace.jsonl":
            raise ValueError("the demo must not write into the submitted trace")
        self.cases, self.solver, self.connect = cases, solver, connect
        self.contracts, self.trace_path, self.policy = contracts, trace_path, policy
        self.threads: dict[str, Data] = {}  # threadId -> last output

    async def run(self, request: RunAgentInput) -> AsyncIterator[BaseEvent]:
        """RUN_STARTED first, then exactly one of RUN_FINISHED / RUN_ERROR last."""
        ids = {"thread_id": request.thread_id, "run_id": request.run_id}
        yield RunStartedEvent(**ids)
        queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
        work = asyncio.create_task(self._work(request, queue.put_nowait))
        work.add_done_callback(lambda _: queue.put_nowait(None))  # always ends the loop
        try:
            while (event := await queue.get()) is not None:
                yield event
            error = None if work.cancelled() else work.exception()
            if error is None and not work.cancelled():
                yield RunFinishedEvent(**ids)
            else:
                cause = leaf(error) if error else RuntimeError("run was cancelled")
                yield RunErrorEvent(message=f"{type(cause).__name__}: {cause}"[:300],
                                    code="INVESTIGATION_FAILED")
        finally:
            work.cancel()  # the user closed the tab: stop calling the MCP server

    async def _work(self, request: RunAgentInput, put: Put) -> None:
        text = next((m.content for m in reversed(request.messages)
                     if m.role == "user" and isinstance(m.content, str)), "").strip()
        previous = self.threads.get(request.thread_id)
        case_id = next((w for w in re.findall(r"[A-Z0-9][A-Z0-9_-]{2,63}", text)
                        if w in self.cases), None)
        asks_about_previous = previous and case_id == previous["case_id"] and text != case_id
        if case_id and not asks_about_previous:
            output = await self._investigate(self.cases[case_id], put)
            self.threads.pop(request.thread_id, None)
            self.threads[request.thread_id] = output
            while len(self.threads) > MAX_THREADS:
                self.threads.pop(next(iter(self.threads)))  # drop the oldest
            reply = summary(output)
        elif re.search(r"\b[A-Z0-9]+_[A-Z]+_\d+\b", text) and not case_id:
            reply = "Không có case này trong bộ dữ liệu."
        elif previous:
            reply = answer(text, previous)
        else:
            reply = "Hãy điều tra một case trước, ví dụ gõ mã case."
        message_id = new_id("msg")
        put(TextMessageStartEvent(message_id=message_id, role="assistant"))
        put(TextMessageContentEvent(message_id=message_id, delta=reply))
        put(TextMessageEndEvent(message_id=message_id))

    async def _investigate(self, case: Data, put: Put) -> Data:
        """Same life cycle as `day24 run` for one case, including its fallback."""
        case_id = case["case_id"]
        put(StateSnapshotEvent(snapshot={"case_id": case_id, "status": "running",
                                         "timeline": [], "failed_attempts": [], "output": None}))
        trace = ObservingTrace(TraceWriter(self.trace_path, self.contracts), put)
        try:
            async with self.connect() as raw:
                gateway = ObservingGateway(
                    ResilientGateway(AttemptObserver(raw, put), self.policy), put)
                trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                try:
                    output = await self.solver(case, gateway, trace)
                except GatewayError as exc:
                    output = insufficient_evidence_output(case_id, reason=f"TOOL_{exc.kind}")
                    emit_fallback_trace(trace, case_id, f"TOOL_{exc.kind}")
                self.contracts.validate_output(output, case_id)
                trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
        except Exception:
            put(patch("replace", "/status", "error"))
            raise
        put(patch("replace", "/output", output))
        put(patch("replace", "/status", "done"))
        return output
