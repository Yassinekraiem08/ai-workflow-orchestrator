from typing import Any, ClassVar

from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolResult
from app.utils.helpers import ms_since, utcnow

# Simulated in-memory "database" for the tool — in production this would
# connect to a real data source via SQLAlchemy or another client.
_MOCK_INCIDENT_DB: list[dict[str, Any]] = [
    {"id": "INC-001", "service": "payment-api", "status": "open", "severity": "high", "created_at": "2026-03-19"},
    {"id": "INC-002", "service": "auth-service", "status": "resolved", "severity": "medium", "created_at": "2026-03-18"},
    {"id": "INC-003", "service": "database", "status": "open", "severity": "critical", "created_at": "2026-03-20"},
]


class DatabaseQueryInput(BaseModel):
    query_type: str = "incidents"
    filters: dict[str, Any] | None = None
    limit: int = Field(default=10, ge=1)


class DatabaseQueryTool(BaseTool):
    name: ClassVar[str] = "database_query"
    description: ClassVar[str] = (
        "Searches sample incidents using exact field matches. Results are illustrative only."
    )
    input_schema: ClassVar[type[BaseModel]] = DatabaseQueryInput

    async def execute(self, arguments: dict[str, Any]) -> ToolResult:
        start = utcnow()
        try:
            args = DatabaseQueryInput(**arguments)
        except Exception as e:
            return ToolResult(
                tool_name=self.name,
                success=False,
                output={},
                error=f"Invalid arguments: {e}",
                latency_ms=0,
            )

        if args.query_type not in {"incidents", "recent_errors"}:
            return ToolResult(
                tool_name=self.name,
                success=False,
                output={},
                error=f"Unknown query_type: '{args.query_type}'. Supported: incidents, recent_errors",
                latency_ms=ms_since(start),
            )

        records = _MOCK_INCIDENT_DB
        if args.query_type == "recent_errors":
            records = [row for row in records if row["status"] == "open"]
        for key, value in (args.filters or {}).items():
            records = [row for row in records if key in row and row[key] == value]
        records = records[:args.limit]
        return ToolResult(
            tool_name=self.name,
            success=True,
            output={
                "source": "sample_incidents",
                "query_type": args.query_type,
                "record_count": len(records),
                "records": records,
            },
            latency_ms=ms_since(start),
        )
