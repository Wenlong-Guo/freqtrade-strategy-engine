"""Project-scoped, read-only MCP tools."""

from __future__ import annotations

from typing import Any

from .project import BACKENDS
from .spec import ValidationError, encode_json
from .store import ResearchStore, Store


def serve(store: ResearchStore) -> None:
    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ToolAnnotations
    except ImportError:
        raise ValidationError("Install the mcp extra to start the MCP service.") from None

    server = FastMCP("fse")
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    @server.tool(annotations=read_only)
    def health() -> dict[str, Any]:
        """Report readiness and available research capabilities for this project."""
        return store.health()

    @server.tool(annotations=read_only)
    def task_list(limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """List task identities, goals, and iteration counts for this project."""
        return {"tasks": store.tasks(limit=limit, offset=offset)}

    @server.tool(annotations=read_only)
    def task_get(task: str) -> dict[str, Any]:
        """Read the exact frozen task contract and its iteration identities."""
        record = store.task(task)
        record["contract_json"] = encode_json(record.pop("contract"))
        return record

    @server.tool(annotations=read_only)
    def job_get(job_id: str, include_spec: bool = False) -> dict[str, Any]:
        """Read the job status, with its exact frozen specification on request."""
        record = store.job(job_id, include_spec=include_spec)
        if include_spec:
            record["spec_json"] = encode_json(record.pop("spec"))
        return record

    @server.tool(annotations=read_only)
    def events(after: int = 0, limit: int = 50) -> dict[str, Any]:
        """Read persistent events after a project cursor."""
        return store.events(after=after, limit=limit)

    if isinstance(store, Store) and store.project.backend in BACKENDS and "archive" in store.health()["capabilities"]:
        durable = store

        @server.tool(annotations=read_only)
        def discovery_status(task: str) -> dict[str, Any]:
            """Read optional queue, source and discovery acceptance summaries without scheduling work."""
            from .discovery import status

            return status(durable.project.root, task)

        if "loop" in durable.health()["capabilities"]:
            @server.tool(annotations=read_only)
            def loop_get(task: str) -> dict[str, Any]:
                """Read the loop phase, latest decision, next action, pause reason, and remaining budget."""
                from .loop import loop_status

                status = loop_status(durable, task)
                return {key: status[key] for key in ("task", "state", "phase", "next_action", "pause_reason",
                                                    "budget_remaining")} | {"status_json": encode_json(status)}

        @server.tool(annotations=read_only)
        def job_result(job_id: str, analysis_id: str | None = None) -> dict[str, Any]:
            """Read exact result metadata or an existing hash-bound analysis for this job."""
            if analysis_id is not None:
                record = durable.analysis(job_id, analysis_id)
                record["report_json"] = encode_json(record.pop("report"))
                return record
            record = durable.result(job_id)
            return {"state": record["state"], "result_json": encode_json(record)}

        @server.tool(annotations=read_only)
        def archive_list(job_id: str) -> dict[str, Any]:
            """List archived paths, sizes and SHA-256 digests without returning file contents."""
            return {"artifacts": durable.archive(job_id)}

    server.run(transport="stdio")
