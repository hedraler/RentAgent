"""Serve the built UI with an isolated, offline database for Playwright."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

os.environ.update(
    PYTHON_DOTENV_DISABLED="1",
    RENT_MODEL_SECRET="",
    RENT_AMAP_ACTIVE="0",
    AMAP_WEB_SERVICE_KEY="",
    RENT_PARSER="local",
    RENT_VECTORS="offline",
    RENT_MILVUS="0",
    RENT_LANGFUSE="0",
    RENT_MCP="inprocess",
    RENT_SOURCE="demo",
    RENT_MYSQL_URL="",
    RENT_REDIS_URL="",
    DASHSCOPE_API_KEY="",
    RENT_SECURE_COOKIE="0",
    LANGFUSE_SECRET_KEY="",
    LANGFUSE_PUBLIC_KEY="",
    LANGCHAIN_TRACING_V2="false",
    LANGSMITH_TRACING="false",
)
from backend.app import create_app

if __name__ == "__main__":
    with TemporaryDirectory(prefix="rentagent-ui-") as scratch:
        uvicorn.run(
            create_app(Path(scratch) / "ui.sqlite3"),
            host="127.0.0.1",
            port=18018,
            log_level="warning",
        )
