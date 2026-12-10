"""MCP server `case-review`: a person reviews the agent's conclusions before submission.

It only READS outputs/ and traces/. The single file it writes is review/flags.jsonl.
Run from the repo root: python advanced/mcp_apps/case_review.py
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
HTML_PATH = Path(__file__).with_name("review.html")
REASON_PATTERN = re.compile(r"[A-Z][A-Z0-9_]{2,79}")


def result(text: str, data: dict[str, Any]) -> CallToolResult:
    """Text for hosts without MCP Apps, structured data for the UI."""
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=data)


class ReviewStore:
    def __init__(self, root: Path) -> None:
        self.outputs = root / "outputs"
        self.trace = root / "traces" / "trace.jsonl"
        self.flags_path = root / "review" / "flags.jsonl"
        self._lock = threading.Lock()  # two quick clicks must not write two lines

    @staticmethod
    def _lines(path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        text = path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def output(self, case_id: str) -> dict[str, Any]:
        # Check the format BEFORE building a path: this is what stops "../secrets".
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError("invalid case_id")
        path = self.outputs / f"{case_id}.json"
        if not path.is_file():
            raise ToolError(f"no output for case {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def cases(self) -> list[dict[str, Any]]:
        rows = []
        for path in sorted(self.outputs.glob("*.json")):
            output = json.loads(path.read_text(encoding="utf-8"))
            rows.append({
                "case_id": output["case_id"], **output["assessment"],
                "recommended_refund_brl":
                    output["financial_resolution"]["recommended_refund_brl"],
            })
        return rows

    def flags(self, case_id: str | None = None) -> list[dict[str, Any]]:
        return [f for f in self._lines(self.flags_path) if case_id in (None, f["case_id"])]

    def flag(self, case_id: str, reason_code: str) -> bool:
        """Return True when a new line was written, False when the flag already existed."""
        self.output(case_id)  # the case must exist
        if not REASON_PATTERN.fullmatch(reason_code):
            raise ToolError("invalid reason_code: use UPPER_CASE letters, digits and _")
        with self._lock:
            if any(f["reason_code"] == reason_code for f in self.flags(case_id)):
                return False
            self.flags_path.parent.mkdir(parents=True, exist_ok=True)
            record = {"case_id": case_id, "reason_code": reason_code,
                      "flagged_at": datetime.now(UTC).isoformat(timespec="seconds")}
            with self.flags_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")
            return True

    def review(self, case_id: str) -> dict[str, Any]:
        output = self.output(case_id)
        events = [e for e in self._lines(self.trace) if e["case_id"] == case_id]
        evidence = []
        for ref in output["evidence_refs"]:
            consumers = [
                {"actor": e["actor"], "tool_name": e.get("tool_name")} for e in events
                if e["event_type"] == "tool_result_consumed" and ref in e.get("evidence_refs", [])
            ]
            evidence.append({"evidence_ref": ref, "linked": bool(consumers),
                             "consumed_by": consumers})
        return {
            "case_id": case_id,
            "assessment": output["assessment"],
            "financial_resolution": output["financial_resolution"],
            "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
            "data_conflicts": output["data_conflicts"],
            "timeline": [
                {key: e.get(key) for key in
                 ("occurred_at", "actor", "event_type", "target", "decision_code", "tool_name")}
                for e in events
            ],
            "evidence": evidence,
            "flags": self.flags(case_id),
        }


def build_server(root: Path) -> MCPServer:
    store = ReviewStore(root)
    apps = Apps()
    apps.add_html_resource(UI_URI, HTML_PATH.read_text(encoding="utf-8"),
                           name="case-review", title="Case review", prefers_border=True)

    @apps.tool(resource_uri=UI_URI, title="Review case",
               description="Show the conclusion, refund, trace timeline and evidence of a case.")
    def review_case(case_id: str) -> CallToolResult:
        data = store.review(case_id)
        assessment = data["assessment"]
        unlinked = sum(not e["linked"] for e in data["evidence"])
        return result(
            f"{case_id}: {assessment['primary_issue']} ({assessment['case_status']}), "
            f"confidence {assessment['confidence']}, refund "
            f"{data['financial_resolution']['recommended_refund_brl']:.2f} BRL, "
            f"{len(data['evidence'])} evidence refs ({unlinked} not linked to the trace), "
            f"{len(data['data_conflicts'])} source conflicts, {len(data['flags'])} flags.", data)

    # visibility=["app"]: the host offers this tool to the UI only, so a person decides.
    @apps.tool(resource_uri=UI_URI, visibility=["app"], title="Flag case",
               description="Mark a case for another look. Idempotent per case and reason.")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        created = store.flag(case_id, reason_code)
        state = "flagged" if created else "already flagged"
        return result(f"{case_id}: {state} as {reason_code}.",
                      {"created": created, "flags": store.flags(case_id)})

    server = MCPServer("case-review", extensions=[apps],
                       instructions="Read-only review of finished cases. Start with list_cases.")

    @server.tool(description="List every finished case with its conclusion and refund.")
    def list_cases() -> CallToolResult:
        rows = store.cases()
        lines = [f"{r['case_id']}: {r['primary_issue']}, confidence {r['confidence']}, "
                 f"refund {r['recommended_refund_brl']:.2f} BRL" for r in rows]
        return result("\n".join(lines) or "No outputs yet.", {"cases": rows})

    @server.tool(description="List the cases a person flagged for another look.")
    def list_flagged() -> CallToolResult:
        flags = store.flags()
        lines = [f"{f['case_id']}: {f['reason_code']}" for f in flags]
        return result("\n".join(lines) or "No flagged cases.", {"flags": flags})

    return server


def main() -> None:
    import uvicorn
    from starlette.middleware.cors import CORSMiddleware

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--port", type=int, default=3001)
    parser.add_argument("--host-origin", default="http://localhost:8080",
                        help="web origin of the MCP Apps host allowed to call this server")
    args = parser.parse_args()
    app = build_server(args.root.resolve()).streamable_http_app(
        stateless_http=True, json_response=True)
    # A browser host is another origin, so it needs CORS. Allow that one origin only.
    app = CORSMiddleware(app, allow_origins=[args.host_origin], allow_methods=["*"],
                         allow_headers=["*"], expose_headers=["mcp-session-id"])
    print(f"case-review: http://localhost:{args.port}/mcp (host origin: {args.host_origin})")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
