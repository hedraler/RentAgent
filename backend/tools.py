"""Server-owned tool policy, LangChain binding and a managed stdio MCP session."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Literal

from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel, ConfigDict, Field

from . import cloud, route_provider
from .catalog import ROOT, Batch
from .contracts import PublicUnit
from .telemetry import TOOL_NAMES, current_run, issue

# Cold process imports take the majority of the startup window on a busy host.
# One deadline covers both initialize and tool discovery. Normal reads keep
# their own stricter limit and never inherit that longer handshake timeout.
MCP_START_SECONDS = 20
MCP_HANDSHAKE_SECONDS = 18
MCP_READ_TIMEOUT = timedelta(seconds=4)


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ids: Batch


class Route(Check):
    station: str = Field(min_length=1, max_length=32)
    condition: str = Field(default="工作日09:00前到达", max_length=32)
    mode: Literal["地铁", "公交", "步行", "骑行", "驾车"] = "地铁"


class StdioPool:
    """Keep one child per worker. Each ExitStack is owned by exactly one task."""

    def __init__(self):
        self.ready = asyncio.Event()
        self.restart = asyncio.Event()
        self.session = None
        self.task = None
        self.names = set()
        self.starts = 0

    @asynccontextmanager
    async def _connected(self):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "backend.catalog"],
            cwd=str(ROOT),
            env={"PYTHONUTF8": "1", **route_provider.child_environment()},
        )
        with open(os.devnull, "w") as errlog:  # noqa: ASYNC230 - local null device for subprocess stderr
            async with stdio_client(params, errlog=errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    async with asyncio.timeout(MCP_HANDSHAKE_SECONDS):
                        await session.initialize()
                        catalog = await session.list_tools()
                        names = {t.name for t in catalog.tools}
                        if (
                            names != TOOL_NAMES
                            or len(catalog.tools) != len(names)
                            or getattr(catalog, "nextCursor", None) is not None
                        ):
                            raise ValueError("MCP registry differs from allowlist")
                    self.names = names
                    try:
                        yield session
                    finally:
                        self.names.clear()

    async def _manage(self):
        while True:
            self.restart.clear()
            try:
                async with self._connected() as session:
                    self.session = session
                    self.starts += 1
                    self.ready.set()
                    await self.restart.wait()
            except Exception:  # noqa: BLE001 - MCP child and AnyIO groups may wrap distinct transport errors
                self.names.clear()
            finally:
                self.ready.clear()
                self.session = None
            await asyncio.sleep(0.35)

    async def start(self):
        self.task = asyncio.create_task(self._manage())
        try:
            await asyncio.wait_for(self.ready.wait(), MCP_START_SECONDS)
        except BaseException:
            await self.close()
            raise

    async def invoke(self, name, arguments):
        if name not in TOOL_NAMES:
            raise ValueError("unknown tool")
        await asyncio.wait_for(self.ready.wait(), 3)
        meta = None
        if name == "estimate_routes" and route_provider.enabled():
            run = current_run.get()
            if not run or not run.route_clock:
                raise ConnectionError("Missing route context")
            meta = {"rentagentRun": run.run_id, "rentagentClock": run.route_clock}
        session = self.session
        if session is None:
            raise ConnectionError("MCP transport unavailable")
        try:
            async with asyncio.timeout(MCP_READ_TIMEOUT.total_seconds()):
                result = await session.call_tool(
                    name, arguments, meta=meta, read_timeout_seconds=MCP_READ_TIMEOUT
                )
        except Exception:  # noqa: BLE001 - restart on protocol and connection exceptions; never forward payloads
            # Several reads can share a child. A second failure on the old
            # session must not tear down a replacement that is already ready.
            if session is self.session:
                self.ready.clear()
                self.restart.set()
            raise ConnectionError("MCP transport unavailable") from None
        if result.isError:
            raise ConnectionError("MCP tool error")
        return result.content

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


def _tool(name, dispatch):
    schema = Check if name == "check_units" else Route

    async def invoke(**kwargs):
        return await dispatch(name, **kwargs)

    return StructuredTool.from_function(
        name=name,
        args_schema=schema,
        coroutine=invoke,
        description=(
            "核验候选单元最新资料和可租状态，必须先于通勤查询。"
            if schema is Check
            else "只查询已核验、还缺通勤数据的单元，保留时点和交通方式。"
        ),
    )


async def execute(name: str, args: dict, *, dispatch, use_model=False):
    """A suggestion cannot change the approved unit set, destination, or data source."""
    if name not in {"check_units", "estimate_routes"}:
        raise ValueError("tool outside workflow")
    run = current_run.get()
    if run and len(run.tools) >= 6:
        raise ConnectionError("tool limit")
    tools = {n: _tool(n, dispatch) for n in ("check_units", "estimate_routes")}
    tool = tools[name]
    checked = tool.args_schema.model_validate(args)
    source = "policy"
    if use_model and os.getenv("RENT_PARSER") == "qwen":
        try:
            stage = "候选待核验" if name == "check_units" else "已核验，待补查路线"
            message = await cloud.chat(
                [
                    {
                        "role": "system",
                        "content": "按状态选择恰好一个只读工具。参数来自可信状态，必须保持编号、次序、终点与时间。禁止增删字段值。",
                    },
                    {
                        "role": "user",
                        "content": json.dumps({"状态": stage, "参数": args}, ensure_ascii=False),
                    },
                ],
                tools=[convert_to_openai_tool(t) for t in tools.values()],
                kind="tool_choice",
                max_tokens=180,
            )
            [suggestion] = message["tool_calls"]
            fn = suggestion["function"]
            candidate = tool.args_schema.model_validate_json(fn["arguments"])
            if fn["name"] != name or candidate != checked:
                raise ValueError("plan mismatch")
            tool, args, source = tools[fn["name"]], candidate.model_dump(), "qwen"
        except (cloud.CloudError, KeyError, TypeError, ValueError):
            issue("tool_policy_fallback")
    t0 = time.perf_counter()
    entry = {"name": name, "ids": list(checked.ids), "source": source, "status": "failed"}
    if isinstance(checked, Route) and run:
        entry["matchesPlan"] = run.route_plan == (checked.station, checked.condition, checked.mode)
        if run.route_plan and not entry["matchesPlan"]:
            raise ValueError("route differs from plan")
    if run:
        run.tools.append(entry)
    try:
        async with asyncio.timeout(4):
            response = await tool.ainvoke(args)
        if not isinstance(response, dict) or set(response) != set(checked.ids):
            raise ConnectionError("invalid tool result")
        if isinstance(checked, Route):
            if any(
                value is not None and (type(value) is not int or not 0 < value <= 1440)
                for value in response.values()
            ):
                raise ConnectionError("invalid tool result")
            entry["knownIds"] = [
                uid
                for uid, minutes in response.items()
                if type(minutes) is int and 0 < minutes <= 1440
            ]
        else:
            for uid, unit in response.items():
                if not isinstance(unit, dict) or unit.get("unitId") != uid:
                    raise ConnectionError("invalid tool result")
                if unit.get("availability") in ("MISSING", "RENTED", "UNAVAILABLE", "OFFLINE"):
                    continue
                try:
                    # Inventory validation cannot supply a travel estimate.
                    if "route" in unit or "minutes" in unit:
                        raise ValueError
                    PublicUnit.model_validate(unit)
                except ValueError:
                    raise ConnectionError("invalid tool result") from None
        entry["status"] = "ok"
        return response
    except TimeoutError:
        entry["status"] = "timeout"
        raise
    finally:
        entry["ms"] = round((time.perf_counter() - t0) * 1000, 2)
