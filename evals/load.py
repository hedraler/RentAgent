"""Local-only RentAgent Docker measurement. Never records payloads, identifiers or cookies."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import time
from collections import Counter
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import httpx
import psutil

from backend.revision import app_fingerprint

from .common import ROOT, latencies, percentile, save

BASE = "http://127.0.0.1:18028/api/agent/v1/"
SERVICES = {f"rentagent-check-{s}-1": s for s in ("web", "api", "mysql", "redis")}
EXPECTED = {
    "mode": "demo",
    "parser": "local",
    "vectors": "offline",
    "mcp": "stdio",
    "storage": "mysql",
    "cache": "redis",
    "langfuse": False,
}
SEARCH = "滨江整租，不超过3200元，通勤到江陵路地铁站35分钟内，工作日九点前到"
RULE = "待确认能撤回吗"
INTERVAL = 15
DURATION = 1800
REPORT = ROOT / "reports" / "load.json"
PROGRESS = ROOT / "runtime" / "load-progress.json"


class StopRun(Exception):
    """A failed precondition is fatal. No further HTTP workload may run."""


def ensure(condition, code="validation"):
    if not condition:
        raise ValueError(code)


def docker(*args):
    # Explicit local pipe ignores the current Docker context, including remote contexts.
    result = subprocess.run(
        ["docker", "--host", "npipe:////./pipe/dockerDesktopLinuxEngine", *args],
        capture_output=True,
        timeout=15,
        encoding="utf8",
        errors="replace",
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise StopRun("docker_" + args[0])
    return result.stdout.strip()


def validate_port():
    endpoint = docker(
        "inspect",
        "--format",
        '{{range (index .NetworkSettings.Ports "8080/tcp")}}{{.HostIp}}:{{.HostPort}}{{end}}',
        "rentagent-check-web-1",
    )
    if endpoint != "127.0.0.1:18028":
        raise StopRun("wrong_port")


def check_health(health):
    if any(health.get(k) != v for k, v in EXPECTED.items()) or health.get("index", {}).get(
        "degraded"
    ):
        raise StopRun("offline_stack_required")


def inventory():
    validate_port()
    resource = {}
    fields = "{{.Name}} {{.HostConfig.Memory}} {{.HostConfig.NanoCpus}} {{.SizeRw}} {{.RestartCount}} {{.State.OOMKilled}}"
    for line in docker("inspect", "--size", "--format", fields, *SERVICES).splitlines():
        name, memory, cpu, layer, restarts, oom = line.split()
        service = SERVICES[name.lstrip("/")]
        resource[service] = {
            "memoryLimitBytes": int(memory),
            "cpuQuotaNano": int(cpu),
            "writableLayerBytes": int(layer),
            "restarts": int(restarts),
            "oomKilled": oom == "true",
        }
    for service, path in [("api", "/app/runtime"), ("mysql", "/var/lib/mysql")]:
        value = docker("exec", f"rentagent-check-{service}-1", "du", "-sk", path)
        resource[service]["dataKiB"] = int(value.split()[0])
    # Linux cgroup v2 peaks span the cgroup lifetime. This is not VM-wide swap.
    for container, service in SERVICES.items():
        try:
            fields = docker(
                "exec",
                container,
                "cat",
                "/sys/fs/cgroup/memory.swap.current",
                "/sys/fs/cgroup/memory.peak",
                "/sys/fs/cgroup/memory.swap.peak",
                "/sys/fs/cgroup/memory.events",
            ).splitlines()
            events = dict(item.split() for item in fields[3:])
            resource[service]["cgroup"] = {
                "swapBytes": int(fields[0]),
                "memoryPeakBytes": int(fields[1]),
                "swapPeakBytes": int(fields[2]),
                "oomKills": int(events["oom_kill"]),
            }
        except (StopRun, ValueError, KeyError, IndexError):
            resource[service]["cgroup"] = None
    return resource


def size_mib(s):
    value, unit = re.fullmatch(r"([\d.]+)\s*([KMGT]?i?B)", s.strip(), re.IGNORECASE).groups()
    unit = unit.upper()
    exponent = "BKMGT".index(unit[0])
    return float(value) * (1024 if "I" in unit else 1000) ** exponent / 2**20


def docker_stats():
    template = "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.PIDs}}"
    rows = {}
    for line in docker("stats", "--no-stream", "--format", template, *SERVICES).splitlines():
        name, cpu, memory, pids = line.split("|")
        rows[SERVICES[name]] = {
            "cpuPct": float(cpu.removesuffix("%")),
            "memoryMiB": round(size_mib(memory.split("/")[0]), 3),
            "pids": int(pids),
        }
    ensure(len(rows) == len(SERVICES))
    rows["combined"] = {
        key: round(sum(s[key] for s in rows.values()), 3) for key in ("cpuPct", "memoryMiB", "pids")
    }
    return rows


def host_stats():
    swap = psutil.swap_memory()
    ram = psutil.virtual_memory()
    return {
        "cpuPct": psutil.cpu_percent(),
        "availableMiB": round(ram.available / 2**20, 2),
        "physicalMiB": round(ram.total / 2**20, 2),
        "pagefileUsedMiB": round(swap.used / 2**20, 2),
        "pagefileTotalMiB": round(swap.total / 2**20, 2),
    }


def elapsed(t0):
    return round((time.perf_counter() - t0) * 1000, 3)


def summary(rows):
    ok = [r for r in rows if not r.get("error")]
    return {
        "attempts": len(rows),
        "successful": len(ok),
        "errors": dict(Counter(r["error"] for r in rows if r.get("error"))),
        "timeouts": sum(r.get("error") == "timeout" for r in rows),
        "degraded": sum(bool(r.get("degraded")) for r in rows),
        **{
            k: latencies([r[k] for r in ok if k in r])
            for k in ("ms", "firstProgress", "firstAnswer", "completed")
            if any(k in r for r in rows)
        },
    }


def grouped(rows, key):
    return {
        name: summary([r for r in rows if r[key] == name])
        for name in sorted({r[key] for r in rows})
    }


def describe(samples):
    if not samples:
        return {}
    totals = {}
    for service in [*SERVICES.values(), "combined", "host"]:
        totals[service] = {}
        for key in samples[0][service]:
            values = [s[service][key] for s in samples]
            totals[service][key] = {
                "min": min(values),
                "max": max(values),
                "p50": percentile(values, 0.5),
                "p95": percentile(values, 0.95),
            }
    return totals


class Client:
    def __init__(self, http, report):
        self.http, self.report = http, report
        self.session = ""
        self.version = 0
        self.draft = None
        self.receipt = None
        self.phase = "setup"
        self.task = {}

    async def request(self, key, path, data=None):
        entry = {"phase": self.phase, "endpoint": key}
        self.report["requests"].append(entry)
        started = time.perf_counter()
        try:
            async with asyncio.timeout(40):
                if key == "runs":
                    return await self.sse(path, data, started, entry)
                response = await self.http.request(
                    "GET" if data is None else "POST", path, json=data
                )
                entry["http"] = response.status_code
                ensure(response.status_code == 200)
                return response.json()
        except (TimeoutError, httpx.TimeoutException):
            entry["error"] = "timeout"
            raise
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            entry["error"] = "http_or_payload"
            raise
        finally:
            entry["ms"] = elapsed(started)

    async def sse(self, path, data, started, entry):
        done = None
        seq = 0
        async with self.http.stream("POST", path, json=data) as resp:
            entry["http"] = resp.status_code
            ensure(
                resp.status_code == 200
                and "text/event-stream" in resp.headers.get("content-type", "")
            )
            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                point = elapsed(started)
                packet = json.loads(line[6:])
                seq += 1
                ensure(done is None and packet["seq"] == seq)
                event = packet["type"]
                if event == "progress":
                    self.task.setdefault("firstProgress", point)
                if event == "answer_delta" and packet["text"]:
                    self.task.setdefault("firstAnswer", point)
                if event == "completed":
                    self.task["completed"] = point
                    done = packet
                if event == "failed":
                    if packet.get("reason") == "timeout" or "超时" in packet.get("message", ""):
                        raise TimeoutError
                    raise ValueError("sse_failed")
        ensure(done and "firstProgress" in self.task and "firstAnswer" in self.task)
        return done

    async def start(self):
        result = await self.request("sessions", "sessions", {"profile": "甲"})
        ensure(re.fullmatch(r"[a-f0-9]{32}", result["sessionId"]))
        self.session = "sessions/" + result["sessionId"]

    async def run(self, kind):
        done = await self.request(
            "runs",
            self.session + "/runs",
            {
                "text": SEARCH if kind == "search" else RULE,
                "clientMessageId": str(uuid4()),
                "version": self.version,
            },
        )
        view = done["view"]
        self.version = view["version"]
        trace = view["lastRun"]
        if trace["usage"]["calls"] != 0:
            raise StopRun("nonlocal_call")
        if trace["degraded"]:
            self.task["degraded"] = True
        ensure(trace["status"] == "completed" and done["action"] == kind)
        if kind == "search":
            ensure({u["unitId"] for u in view["units"]} == {"U102", "U103"})
            ensure(all(u["minutes"] <= 35 for u in view["units"]))
            self.task["candidateCache"] = trace["retrieval"].get("candidateCache", "unavailable")
            self.task["routeReuse"] = sum(len(ids) for ids in trace.get("routeReuse", {}).values())
            ensure(any(t["name"] == "check_units" and t["status"] == "ok" for t in trace["tools"]))
        else:
            citation = view["messages"][-1]["citations"][0]
            ensure(citation["id"] == "R01" and citation["version"] == 2)

    async def book_once(self):
        ensure(self.draft is None)
        slots = await self.request("slots", self.session + "/slots/U102")
        ensure(slots["simulated"] and len(slots["slots"]) >= 2)
        view = await self.request(
            "drafts",
            self.session + "/drafts",
            {"unitId": "U102", "slot": slots["slots"][-1], "version": self.version},
        )
        self.draft = view["draft"]
        ensure(
            self.draft["simulated"] and not self.draft["feeFen"] and self.draft["unitId"] == "U102"
        )
        ensure(re.fullmatch(r"[a-f0-9-]{36}", self.draft["draftId"]))
        await self.replay()

    async def replay(self):
        draft = self.draft
        result = await self.request(
            "confirm",
            "booking-drafts/" + draft["draftId"] + "/confirm",
            {key: draft[key] for key in ("confirmationToken", "draftVersion")},
        )
        receipt = result["booking"]
        ensure(
            receipt["simulated"]
            and receipt["status"] == "REQUESTED"
            and receipt["requestId"] == draft["requestId"]
        )
        if self.receipt is not None:
            ensure(receipt["id"] == self.receipt)
        self.receipt = receipt["id"]
        op = await self.request("lookup", "booking-operations/" + draft["draftId"])
        ensure(op["status"] == "COMPLETED" and op["booking"]["id"] == self.receipt)
        calendar = await self.request("calendar", self.session + "/calendar")
        ensure(len(calendar["bookings"]) == 1 and calendar["bookings"][0]["id"] == self.receipt)

    async def perform(self, phase, kind, attempt):
        self.phase = phase
        self.task = {
            "phase": phase,
            "task": kind,
            "round": attempt,
            "startMs": elapsed(self.report["_start"]),
        }
        self.report["tasks"].append(self.task)
        started = time.perf_counter()
        try:
            if kind == "confirm":
                await self.book_once()
            elif kind == "replay":
                await self.replay()
            else:
                await self.run(kind)
        except (TimeoutError, httpx.TimeoutException):
            self.task["error"] = "timeout"
        except httpx.HTTPError:
            self.task["error"] = "network"
        except (ValueError, KeyError, IndexError, TypeError):
            self.task["error"] = "response_or_business"
        finally:
            self.task["ms"] = elapsed(started)
        return not self.task.get("error")


async def sample(report, phase):
    started = time.perf_counter()
    try:
        containers = await asyncio.to_thread(docker_stats)
        report["samples"].append(
            {
                "phase": phase,
                "atMs": elapsed(report["_start"]),
                "collectionMs": elapsed(started),
                "host": host_stats(),
                **containers,
            }
        )
    except (
        StopRun,
        OSError,
        subprocess.TimeoutExpired,
        ValueError,
        AttributeError,
        KeyError,
    ):
        report["measurementErrors"] += 1


async def guard(http):
    await asyncio.to_thread(validate_port)
    response = await http.get("health")
    if response.status_code != 200:
        raise StopRun("health_unavailable")
    health = response.json()
    check_health(health)
    if health.get("routes") != "sample" or health.get("appSha256") != app_fingerprint():
        raise StopRun("unexpected_api_version_or_map_provider")
    return {key: health[key] for key in (*EXPECTED, "appSha256", "routes")}


async def exercise(report, clients):
    for person in clients:
        await person.start()
    booking = clients[-1]
    if not await booking.perform("setup", "search", 0) or not await booking.perform(
        "setup", "confirm", 0
    ):
        raise StopRun("setup_validation")
    for size in (1, 2, 4, 8):
        phase = f"parallel_{size}"
        monitor = asyncio.create_task(sample(report, phase))
        for n in range(6):
            await asyncio.gather(
                *(
                    person.perform(phase, "search" if (n + i) % 2 == 0 else "rules", n)
                    for i, person in enumerate(clients[:size])
                )
            )
        await monitor
    await guard(clients[0].http)
    started = time.perf_counter()
    report["soakStartMs"] = elapsed(report["_start"])
    for n in range(DURATION // INTERVAL + 1):
        await asyncio.sleep(max(0.0, started + n * INTERVAL - time.perf_counter()))
        if n and n % 20 == 0:
            await guard(clients[0].http)
        if n % 2 == 0:
            monitor = asyncio.create_task(sample(report, "soak"))
        actions = ((clients[0], "search"), (clients[1], "rules"), (booking, "replay"))
        batch = [actions[n % 3]]
        if n % 2:
            batch.append(actions[(n + 1) % 3])
        await asyncio.gather(*(person.perform("soak", kind, n) for person, kind in batch))
        report["soakSeconds"] = round(time.perf_counter() - started, 3)
        if n % 2 == 0:
            await monitor
        if n % 4 == 0:
            save(PROGRESS, {k: v for k, v in report.items() if k != "_start"})
            print(
                f"soak {n * INTERVAL}s, tasks {len(report['tasks'])}, samples {len(report['samples'])}",
                flush=True,
            )


def finish(report):
    report["durationSeconds"] = round(time.perf_counter() - report.pop("_start"), 3)
    report["ended"] = datetime.now(UTC).isoformat()
    report["requestsByEndpoint"] = grouped(report["requests"], "endpoint")
    report["tasksByPhase"] = grouped(report["tasks"], "phase")
    report["tasksByKind"] = grouped(report["tasks"], "task")
    soak = [r for r in report["tasks"] if r["phase"] == "soak"]
    report["soakByKind"] = grouped(soak, "task")
    report["soakRequests"] = grouped(
        [r for r in report["requests"] if r["phase"] == "soak"], "endpoint"
    )
    report["soakResources"] = describe([r for r in report["samples"] if r["phase"] == "soak"])
    report["complete"] = report.get("soakSeconds", 0) >= DURATION and not report.get("stopped")
    report["taskSummary"] = summary(report["tasks"])
    report["requestSummary"] = summary(report["requests"])
    report["passed"] = workload_passed(report)
    return report


def workload_passed(report):
    """Completion and success are separate, including the housekeeping check."""
    soak = [r for r in report["tasks"] if r["phase"] == "soak"]
    samples = [r for r in report["samples"] if r["phase"] == "soak"]
    return bool(
        report["complete"]
        and report.get("slotReleased")
        and not report["measurementErrors"]
        and len(samples) == DURATION // (INTERVAL * 2) + 1
        and Counter(r["round"] for r in soak)
        == Counter({i: 1 + i % 2 for i in range(DURATION // INTERVAL + 1)})
        and report["taskSummary"]["attempts"] == report["taskSummary"]["successful"] == 273
        and report["requestSummary"]["attempts"] == report["requestSummary"]["successful"] == 406
        and not report["taskSummary"]["degraded"]
        and all(
            not report["after"][s]["oomKilled"]
            and report["after"][s]["restarts"] == report["before"][s]["restarts"]
            and (report["after"][s].get("cgroup") or {}).get("oomKills", 0)
            == (report["before"][s].get("cgroup") or {}).get("oomKills", 0)
            for s in SERVICES.values()
        )
    )


async def main(preflight):
    report = {
        "started": datetime.now(UTC).isoformat(),
        "_start": time.perf_counter(),
        "intervalSeconds": INTERVAL,
        "tasks": [],
        "requests": [],
        "samples": [],
        "measurementErrors": 0,
        "vmSwap": None,
        "target": "rentagent-check",
        "health": EXPECTED,
    }
    async with AsyncExitStack() as stack:
        clients = [
            Client(
                await stack.enter_async_context(
                    httpx.AsyncClient(
                        base_url=BASE,
                        trust_env=False,
                        follow_redirects=False,
                        timeout=40,
                    )
                ),
                report,
            )
            for _ in range(9)
        ]
        report["health"] = await guard(clients[0].http)
        report["before"] = await asyncio.to_thread(inventory)
        psutil.cpu_percent()
        await sample(report, "idle")
        if not report["samples"]:
            raise StopRun("stats_unavailable")
        if preflight:
            print("Local isolated stack verified. No workload sent.")
            return
        try:
            await exercise(report, clients)
            report["after"] = await asyncio.to_thread(inventory)
            # Release only the slot reserved by this run. Exclude this housekeeping
            # request from the fixed workload, and retain the original receipt in history.
            booking = clients[-1]
            ensure(booking.draft and booking.receipt, "missing_test_booking")
            release = await booking.http.post(
                booking.session + "/bookings/" + booking.draft["requestId"] + "/withdraw",
                json={"confirmed": True},
            )
            receipt = release.raise_for_status().json()["booking"]
            ensure(
                receipt["status"] == "WITHDRAWN" and receipt["id"] == booking.receipt,
                "withdrawal_failed",
            )
            report["slotReleased"] = True
        except (
            StopRun,
            httpx.HTTPError,
            OSError,
            subprocess.TimeoutExpired,
            ValueError,
            KeyError,
        ) as exc:
            report["stopped"] = str(exc) if isinstance(exc, StopRun) else type(exc).__name__
        finish(report)
        save(REPORT if report["complete"] else PROGRESS, report)
        print(
            json.dumps(
                {
                    k: report.get(k)
                    for k in (
                        "complete",
                        "passed",
                        "stopped",
                        "soakSeconds",
                        "taskSummary",
                        "requestSummary",
                    )
                }
            )
        )
        if not report["passed"]:
            raise SystemExit(1)


def report_text(data):
    """Build a readable summary from the saved samples, without rerunning the workload."""
    ensure(data["target"] == "rentagent-check" and data["complete"])
    check_health(data["health"])
    if "passed" in data:
        ensure(data["passed"] == workload_passed(data), "incorrect_overall_status")
    tasks = [r for r in data["tasks"] if r["phase"] == "soak"]
    requests = [r for r in data["requests"] if r["phase"] == "soak"]
    samples = [s for s in data["samples"] if s["phase"] == "soak"]
    ensure({r["round"] for r in tasks} == set(range(DURATION // INTERVAL + 1)))
    ensure(data["soakSeconds"] >= DURATION and samples)
    ensure(grouped(tasks, "task") == data["soakByKind"])
    ensure(grouped(requests, "endpoint") == data["soakRequests"])
    ensure(describe(samples) == data["soakResources"])
    ensure(
        summary(data["tasks"]) == data["taskSummary"]
        and summary(data["requests"]) == data["requestSummary"]
    )
    soak = summary(tasks)
    req = summary(requests)
    phases = grouped(data["tasks"], "phase")
    ensure(phases == data["tasksByPhase"])
    begin = datetime.fromisoformat(data["started"]) + timedelta(milliseconds=data["soakStartMs"])
    begin = begin.astimezone(timezone(timedelta(hours=8)))
    end = begin + timedelta(seconds=data["soakSeconds"])
    labels = {
        "search": "找房和通勤",
        "rules": "规则问答",
        "replay": "重放确认、查单和核对日历",
    }
    endpoints = {
        "sessions": "创建会话",
        "runs": "对话 SSE",
        "slots": "时段",
        "drafts": "预览",
        "confirm": "确认",
        "lookup": "查单",
        "calendar": "日历",
    }

    def pair(r, k):
        if k not in r or not r[k]["n"]:
            return "—"
        return f"{r[k]['p50Ms']:.2f} / {r[k]['p95Ms']:.2f}"

    def task_row(label, r):
        return (
            f"| {label} | {r['successful']} / {r['attempts']} | {pair(r, 'firstProgress')} | "
            f"{pair(r, 'firstAnswer')} | {pair(r, 'completed')} | {pair(r, 'ms')} |"
        )

    lines = [
        "# RentAgent 本机低并发实测",
        "",
        (
            f"持续阶段从上海时间 {begin:%Y-%m-%d %H:%M:%S} 到 {end:%H:%M:%S}，"
            f"共 {data['soakSeconds']:.2f} 秒。{soak['attempts']} 项任务中有 {soak['successful']} 项通过业务断言，"
            f"{soak['timeouts']} 项超时，{soak['degraded']} 项报告降级。"
            f"业务 HTTP 请求成功 {req['successful']} / {req['attempts']}，超时 {req['timeouts']} 次。"
        ),
        "",
        (
            "测试经本机 Nginx 转发，使用离线解析和本地向量，连接独立 MySQL、Redis 和 stdio MCP。"
            "数据只反映这台 Windows 主机的 Docker Desktop 演示环境。云模型耗时、真实用户流量及同机其他业务的变化均未测量。"
        ),
        "",
        "## 任务延迟",
        "",
        (
            "每格为 P50 / P95，单位毫秒。首进度、首回答和完成事件仅统计 SSE。任务总耗时包含响应读完和业务检查。"
            "1 到 8 并发每档各跑 6 轮，持续阶段按 15 秒间隔交替发起 1 或 2 项任务。"
        ),
        "",
        "| 阶段或任务 | 通过 / 尝试 | 首进度 | 首回答 | 完成事件 | 任务总耗时 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
        *[task_row(f"{n} 并发", phases[f"parallel_{n}"]) for n in (1, 2, 4, 8)],
        *[task_row("持续 · " + label, data["soakByKind"][key]) for key, label in labels.items()],
        "",
        (
            "初始阶段只创建一笔模拟申请。持续阶段每次重放都使用原确认请求，核对回执一致且本人日历只有一条记录。"
            "首次写入与重放的耗时分开统计。"
        ),
        "",
        "## HTTP 请求",
        "",
        "全程包含初始化、并发和持续阶段，未计健康探测。首次确认只有一个样本。",
        "",
        "| 路径类型 | 全程通过 / 尝试 | 全程 P50 / P95 毫秒 | 持续期通过 / 尝试 | 持续期 P50 / P95 毫秒 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    if data.get("slotReleased"):
        searches = [t for t in tasks if t["task"] == "search"]
        hits = sum(t.get("candidateCache") == "hit" for t in searches)
        lines[lines.index("## HTTP 请求") : lines.index("## HTTP 请求")] = [
            f"持续期 {len(searches)} 次找房中有 {hits} 次命中 Redis 候选缓存。每次都必须重新核验可租状态。"
            "测量结束后按本轮原请求号撤回模拟申请并核对回执。该清理请求不计入压测样本。",
            "",
        ]
    for key, label in endpoints.items():
        row = data["requestsByEndpoint"][key]
        s = data["soakRequests"].get(key)
        count = f"{s['successful']} / {s['attempts']}" if s else "—"
        lines.append(
            f"| {label} | {row['successful']} / {row['attempts']} | {pair(row, 'ms')} | {count} | {pair(s or {}, 'ms')} |"
        )
    first = next(r for r in data["requests"] if r["endpoint"] == "confirm")
    lines += [
        "",
        (
            f"首次确认 POST 为 {first['ms']:.2f} 毫秒。全程 {len(data['requests'])} 次业务请求，"
            f"{len(data['tasks'])} 项任务。详细时间、HTTP 状态和失败分类均见 [JSON 记录](load.json)。"
        ),
        "",
        "## 持续阶段的资源样本",
        "",
        (
            f"每 30 秒采样，持续阶段共 {len(samples)} 个样本，全程采样失败 {data['measurementErrors']} 次。"
            "CPU 以 Docker 统计口径计，100% 约为一个逻辑核心。合计先对同一轮求和，再算分位数。"
            "表中最大值仅是实际采到的最大读数，短时峰值可能落在两次采样之间。"
        ),
        "",
        "| 服务 | CPU P50 / P95 / 最大（%） | 内存 P50 / P95 / 最大（MiB） | 内存上限 MiB | 重启增量 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for service in (*SERVICES.values(), "combined"):
        stat = data["soakResources"][service]
        cells = [
            " / ".join(f"{stat[k][n]:.2f}" for n in ("p50", "p95", "max"))
            for k in ("cpuPct", "memoryMiB")
        ]
        before, after = data["before"].get(service), data["after"].get(service)
        limit = round(before["memoryLimitBytes"] / 2**20) if before else "—"
        delta = after["restarts"] - before["restarts"] if before else "—"
        name = "四容器合计" if service == "combined" else service
        lines.append(f"| {name} | {cells[0]} | {cells[1]} | {limit} | {delta} |")
    if all(data["after"][name].get("cgroup") for name in SERVICES.values()):
        lines += [
            "",
            "下表是容器 cgroup v2 自创建起的峰值，时间范围可以早于本次压测。"
            "各容器达到峰值的时刻可能不同，不能把峰值相加当作同时占用。",
            "",
            "| 容器 | 内存峰值 MiB | swap 峰值 MiB | 结束时 swap MiB | 本轮 OOM 终止数 |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
        for name in SERVICES.values():
            peak = data["after"][name]["cgroup"]
            prior = data["before"][name].get("cgroup")
            delta = peak["oomKills"] - prior["oomKills"] if prior else "—"
            lines.append(
                f"| {name} | {peak['memoryPeakBytes'] / 2**20:.2f} | {peak['swapPeakBytes'] / 2**20:.2f} | "
                f"{peak['swapBytes'] / 2**20:.2f} | {delta} |"
            )
    host = data["soakResources"]["host"]
    lines += [
        "",
        (
            f"主机物理内存 {host['physicalMiB']['max']:.0f} MiB，最低可用 {host['availableMiB']['min']:.0f} MiB。"
            f"全机 CPU 的 P95 为 {host['cpuPct']['p95']:.1f}%。"
            f"Windows 页面文件占用范围 {host['pagefileUsedMiB']['min']:.0f} 至 {host['pagefileUsedMiB']['max']:.0f} MiB。"
            "宿主数据包含其他进程。未读取 Docker 虚拟机的 swap 或换页速率。"
        ),
        "",
        "## 磁盘",
        "",
        "下表为初始化前和持续阶段结束后的实际目录大小，包含索引、跟踪以及数据库文件。容器可写层另列于 JSON。",
        "",
        "| 目录 | 开始 KiB | 结束 KiB | 变化 KiB |",
        "| --- | ---: | ---: | ---: |",
    ]
    for service, path in [("api", "/app/runtime"), ("mysql", "/var/lib/mysql")]:
        start, end_size = (data[k][service]["dataKiB"] for k in ("before", "after"))
        lines.append(f"| {path} | {start} | {end_size} | {end_size - start:+d} |")
    lines += [
        "",
        "[测试方法与限制](../docs/load-method.md) · [测试脚本](../evals/load.py)",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument(
        "--summarize",
        action="store_true",
        help="Only rebuild Markdown from reports/load.json. No Docker or HTTP access.",
    )
    actions.add_argument(
        "--preflight",
        action="store_true",
        help="Only check the stack. No session creation.",
    )
    try:
        args = parser.parse_args()
        if args.summarize:
            REPORT.with_suffix(".md").write_text(
                report_text(json.loads(REPORT.read_text("utf8"))), "utf8"
            )
        else:
            asyncio.run(main(args.preflight))
    except (
        OSError,
        httpx.HTTPError,
        StopRun,
        ValueError,
        KeyError,
        subprocess.TimeoutExpired,
    ) as error:
        raise SystemExit(
            str(error) if isinstance(error, StopRun) else type(error).__name__
        ) from None
