"""Export the FastAPI contract and the read-only MCP registry without starting any service."""

from __future__ import annotations

import asyncio
import os
from unittest.mock import patch

from .common import ROOT, save


def export():
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        RENT_SOURCE="demo",
        RENT_MODEL_SECRET="",
        RENT_PARSER="local",
        RENT_VECTORS="offline",
        RENT_MILVUS="0",
        RENT_LANGFUSE="0",
        RENT_MYSQL_URL="",
        RENT_REDIS_URL="",
        DASHSCOPE_API_KEY="",
    )
    from backend.app import create_app
    from backend.catalog import mcp
    from backend.telemetry import TOOL_NAMES

    spec = create_app().openapi()
    with patch.dict(os.environ, RENT_SOURCE="enjoyrent", ENJOY_RENT_URL="http://127.0.0.1:18088"):
        integrated = create_app().openapi()
    registry = [t.model_dump(mode="json", exclude_none=True) for t in asyncio.run(mcp.list_tools())]
    if {t["name"] for t in registry} != TOOL_NAMES:
        raise ValueError("MCP tool set differs from policy")
    save(ROOT / "docs/openapi.json", spec)
    save(ROOT / "docs/openapi-enjoyrent.json", integrated)
    save(ROOT / "docs/mcp.json", {"tools": registry})
    print(
        len(spec["paths"]),
        "demo paths,",
        len(integrated["paths"]),
        "EnjoyRent paths and",
        len(registry),
        "demo MCP tools exported.",
    )


if __name__ == "__main__":
    export()
