"""No test may silently consume a user's API key or use shared application data."""

import os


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
    RENT_INDEX_DOCUMENTS="0",
    RENT_RERANK="1",
    RENT_MILVUS="0",
    RENT_SOURCE="demo",
    RENT_LANGFUSE="0",
)
