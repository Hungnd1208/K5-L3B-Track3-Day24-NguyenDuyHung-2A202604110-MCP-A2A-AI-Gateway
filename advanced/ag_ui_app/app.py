"""Web app for the AG-UI demo. Run from the repo root: python advanced/ag_ui_app/app.py"""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator
from pathlib import Path

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from backend import Backend
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from student_agent.cases import load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.workflow import solve_case

INDEX = Path(__file__).with_name("index.html")


def build_app(backend: Backend) -> Starlette:
    async def index(_: Request) -> Response:
        return FileResponse(INDEX)

    async def cases(_: Request) -> Response:
        return JSONResponse(sorted(backend.cases))

    async def agent(request: Request) -> Response:
        # JSON only: another website then needs a CORS preflight, which is never granted.
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"error": "send application/json"}, status_code=415)
        try:
            run_input = RunAgentInput.model_validate_json(await request.body())
        except ValidationError as exc:
            return JSONResponse({"error": f"invalid RunAgentInput: {exc.error_count()} errors"},
                                status_code=422)
        encoder = EventEncoder()

        async def stream() -> AsyncIterator[str]:
            events = backend.run(run_input)
            try:
                async for event in events:
                    yield encoder.encode(event)
            finally:
                await events.aclose()

        return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                                 headers={"Cache-Control": "no-cache"})

    return Starlette(routes=[Route("/", index), Route("/api/cases", cases),
                             Route("/agent", agent, methods=["POST"])])


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    root = args.root.resolve()
    settings = Settings.load(root)
    contracts = Contracts(root / "contracts" / "schemas")
    backend = Backend(
        cases=load_case_set(root).cases, solver=solve_case, contracts=contracts,
        connect=lambda: connect_gateway(settings.mcp_endpoint, settings.team_api_key, contracts),
        trace_path=root / "traces" / "agui-trace.jsonl")
    print(f"AG-UI demo: http://localhost:{args.port} (evidence: {settings.mcp_endpoint})")
    uvicorn.run(build_app(backend), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
