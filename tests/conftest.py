"""No test may silently consume a user's API key or use shared application data."""

import os

import pytest

for key in (
    "DASHSCOPE_API_KEY",
    "AMAP_WEB_SERVICE_KEY",
    "RENT_MODEL_SECRET",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "RENT_MYSQL_URL",
    "RENT_REDIS_URL",
    "LANGCHAIN_API_KEY",
    "LANGSMITH_API_KEY",
):
    os.environ[key] = ""
os.environ.update(
    PYTHON_DOTENV_DISABLED="1",
    RENT_SECURE_COOKIE="0",
    LANGCHAIN_TRACING_V2="false",
    LANGSMITH_TRACING="false",
    RENT_PARSER="local",
    RENT_AMAP_ACTIVE="0",
    RENT_MCP="inprocess",
    RENT_VECTORS="offline",
    RENT_MILVUS="0",
    RENT_SOURCE="demo",
    RENT_LANGFUSE="0",
)


@pytest.fixture(autouse=True)
def _sandbox_billing(tmp_path, monkeypatch):
    monkeypatch.setenv("RENT_LEDGER", str(tmp_path / "test-usage.sqlite3"))
