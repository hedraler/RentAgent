"""Local entry point for authenticated EnjoyRent. Never loads demo credentials or cloud clients."""

import argparse
import os
from pathlib import Path

import uvicorn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="use isolated EnjoyRent port 18088")
    parser.add_argument("--port", type=int, help="local agent port (default 8019, test 18019)")
    args = parser.parse_args()
    backend = 18088 if args.test else 8088
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        RENT_SOURCE="enjoyrent",
        RENT_PARSER="local",
        RENT_VECTORS="offline",
        RENT_AMAP_ACTIVE="0",
        RENT_LANGFUSE="0",
        RENT_REDIS_URL="",
        RENT_MYSQL_URL="",
        RENT_MILVUS="0",
        DASHSCOPE_API_KEY="",
        ENJOY_RENT_URL=f"http://127.0.0.1:{backend}",
        RENT_RUNTIME=str(Path(__file__).resolve().parent / "runtime"),
    )
    uvicorn.run(
        "backend.app:app",
        host="127.0.0.1",
        port=args.port or (18019 if args.test else 8019),
        access_log=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
