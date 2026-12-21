"""Explicit, resume-safe public index job. Administrator authentication stays in this process."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

import httpx

from .. import budget, cloud
from ..enjoy import BASE, platform_url
from .projection import Projection
from .standalone import Connection


class Snapshot:
    def __init__(self, client, bearer):
        self.client = client
        self._headers = {"Authorization": "Bearer " + bearer}
        self.requests = []

    async def __call__(self, after):
        budget.check()
        response = await self.client.get(
            BASE + "/public-index", params={"after": after}, headers=self._headers
        )
        self.requests.append(response.headers.get("X-Request-ID"))
        response.raise_for_status()
        value = response.json()
        if value.get("code") != 0 or not isinstance(value.get("data"), dict):
            raise ValueError("invalid index snapshot")
        return value["data"]


def configured():
    if (os.getenv("RENT_SOURCE") != "enjoyrent" or os.getenv("RENT_ENV") not in ("dev", "test")
        or os.getenv("RENT_VECTORS", "cloud") != "cloud" or os.getenv("RENT_MILVUS", "1") != "1"
        or budget.ledger_path() != budget.LIVE.resolve() or os.getenv("RENT_BUDGET_ID") != budget.BUDGET_ID):
        raise ValueError("an isolated environment and the shared budget are required")
    budget.check()
    return Projection(Path(os.environ["RENT_INDEX_DIR"]), Connection.load())


async def run(generation, resume):
    projection = configured()
    bearer = os.environ.pop("RENT_INDEX_ADMIN_TOKEN", "")
    if not bearer:
        raise ValueError("set a short-lived local admin token for snapshot access")
    async with httpx.AsyncClient(base_url=platform_url(), trust_env=False, timeout=15) as client:
        page = Snapshot(client, bearer)
        with cloud.collect_usage() as usage:
            stats = await projection.sync(page, cloud, generation, resume=resume)
            return dict(stats=stats, requests=page.requests, runId=usage.run_id, usage=usage.summary())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation", default="main")
    parser.add_argument("--from-start", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args.generation, not args.from_start))))
    except budget.BudgetExceeded as exc:
        print(json.dumps(exc.notice, ensure_ascii=False))
        raise SystemExit(budget.STOP_STATUS) from None
    except (httpx.HTTPError, OSError, ValueError, RuntimeError) as exc:
        raise SystemExit("Public index job blocked: " + type(exc).__name__) from None
