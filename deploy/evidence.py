"""Export content-free local evidence with Python 3.11+ and no application imports."""

from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SCALE = 10_000_000
# Independent copy of the rates used to verify each local receipt.
RATES = {"qwen-plus": (8, 20), "text-embedding-v4": (5, 0), "qwen3-rerank": (5, 0)}
PRICING = "https://help.aliyun.com/zh/model-studio/model-pricing"
DISCLAIMER = (
    "按本地账本估算，真实账单未核实。模型按中国内地短文本、非思考模式计价，"
    "不含折扣和免费额度。地图按单次费用上限记账，不计 Token。"
    "每次请求尝试计一次，含重试。未结算预留单列，不计入已记费用。"
    "耗时只统计记录了正数用时的请求，未计时处显示为“—”。"
)
SUITES = {
    "pytest": "final-pytest.xml",
    "Playwright release": "ui-release.xml",
    "Playwright cloud": "ui-cloud.xml",
    "Playwright standalone": "ui-standalone.xml",
}
OVERLAP = "Playwright 各套件可能包含相同用例，分别列出，不跨套件合计。"


def _metrics(rows):
    count = len(rows)
    latency = [r["ms"] for r in rows if r["ms"] > 0]
    cost = sum(r["cost"] for r in rows)
    reserved = sum(r["reserved"] for r in rows)
    return {
        "requests": count,
        "inputTokens": sum(r["input_tokens"] for r in rows),
        "outputTokens": sum(r["output_tokens"] for r in rows),
        "costUnits": cost,
        "reservedUnits": reserved,
        "costCny": cost / SCALE,
        "reservedCny": reserved / SCALE,
        "timedRequests": len(latency),
        "meanMs": round(math.fsum(latency) / len(latency), 2) if latency else None,
        "maxMs": max(latency, default=None),
    }


def cost_report(runtime: Path) -> dict:
    uri = (runtime / "api-usage.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT model, kind, status, input_tokens, output_tokens, cost, reserved, ms FROM usage"
        ).fetchall()

    groups = defaultdict(list)
    for row in rows:
        model, kind, status, prompt, completion, cost, reserved, ms = row
        if not all(isinstance(n, int) and n >= 0 for n in (prompt, completion, cost, reserved)):
            raise ValueError("invalid receipt")
        if not isinstance(ms, (float, int)) or not math.isfinite(ms) or ms < 0:
            raise ValueError("invalid duration")
        if not all(
            isinstance(s, str) and re.fullmatch("[a-z0-9_-]{1,48}", s) for s in (kind, status)
        ):
            raise ValueError("invalid category")
        if (model, kind) == ("amap-transit", "route_map"):
            if prompt or completion:
                raise ValueError("unexpected map tokens")
        elif model in RATES and kind != "route_map":
            inp, out = RATES[model]
            if prompt * inp + completion * out != cost:
                raise ValueError("unreconciled receipt")
        else:
            raise ValueError("unknown rate")
        groups[model, kind, status].append(row)

    return {
        "note": DISCLAIMER,
        "pricingReference": PRICING,
        "unitsPerCny": SCALE,
        "ratesPerTokenUnits": {
            model: {"input": inp, "output": out} for model, (inp, out) in RATES.items()
        },
        "total": _metrics(rows),
        "groups": [
            {"model": model, "kind": kind, "status": status, **_metrics(group)}
            for (model, kind, status), group in sorted(groups.items())
        ],
    }


def cost_markdown(report: dict) -> str:
    lines = [
        "# API 用量与费用",
        "",
        DISCLAIMER,
        "",
        f"每元 {SCALE:,} 个计价单位。[模型价格参考]({PRICING})。"
        "已按下表逐条复核模型记录的 Token 费用。",
        "",
        "| 模型 | 输入单位/Token | 输出单位/Token |",
        "| --- | ---: | ---: |",
        *(f"| {name} | {inp} | {out} |" for name, (inp, out) in RATES.items()),
        "",
        "| 模型 | kind | 状态 | 请求 | 输入 Token | 输出 Token | 费用（元） | "
        "未结算预留（元） | 平均耗时（ms） | 最长耗时（ms） |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in [*report["groups"], {"model": "合计", "kind": "", "status": "", **report["total"]}]:
        mean, maximum = (r["meanMs"], r["maxMs"]) if r["timedRequests"] else ("—", "—")
        lines.append(
            f"| {r['model']} | {r['kind']} | {r['status']} | {r['requests']} | "
            f"{r['inputTokens']} | {r['outputTokens']} | {r['costCny']:.7f} | "
            f"{r['reservedCny']:.7f} | {mean} | {maximum} |"
        )
    return "\n".join(lines) + "\n"


def _known_names() -> tuple[set[str], set[str]]:
    # Only names present in this checkout can leave the XML. Never import test code.
    python = set()
    browser = set()
    for path in (ROOT / "tests").glob("test_*.py"):
        python.update(
            re.findall(
                r"(?m)^\s*(?:async )?def (test_[a-zA-Z0-9_]+)\(",
                path.read_text(encoding="utf-8"),
            )
        )
    for path in (ROOT / "web/e2e").glob("*.ts"):
        browser.update(
            re.findall(
                r"""(?m)^\s*test\(['"]([a-zA-Z0-9 •,.-]+)['"],""",
                path.read_text(encoding="utf-8"),
            )
        )
    browser.update(f"withdrawal rechecks changed calendar after HTTP {n}" for n in (404, 409))
    return python, browser


def _seconds(node: ET.Element) -> float:
    value = float(node.attrib["time"])
    if not math.isfinite(value) or value < 0:
        raise ValueError("invalid duration")
    return value


def _suite(path: Path, label: str, names: set[str]) -> dict:
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    cases = []
    duration = 0.0
    for suite in suites:
        duration += _seconds(suite)
        counts = Counter()
        for case in suite.findall("testcase"):
            title = case.get("name", "")
            if label == "pytest":
                title = title.partition("[")[0]
            if title not in names:
                title = f"case-{len(cases) + 1}"
            result = next(
                (tag for tag in ("error", "failure", "skipped") if case.find(tag) is not None),
                "passed",
            )
            cases.append({"name": title, "result": result, "seconds": _seconds(case)})
            counts[result] += 1
        _validate_counts(suite, counts)
    if not cases:
        raise ValueError("no test results")
    counts = Counter(c["result"] for c in cases)
    _validate_counts(root, counts)
    return {
        "name": label,
        "tests": len(cases),
        "passed": counts["passed"],
        "failures": counts["failure"],
        "errors": counts["error"],
        "skipped": counts["skipped"],
        "seconds": _seconds(root) if "time" in root.attrib else round(duration, 6),
        "cases": cases,
    }


def _validate_counts(node: ET.Element, counts: Counter) -> None:
    for key, count in (
        ("tests", counts.total()),
        ("failures", counts["failure"]),
        ("errors", counts["error"]),
        ("skipped", counts["skipped"]),
    ):
        if key in node.attrib and int(node.attrib[key]) != count:
            raise ValueError("incomplete test results")


def junit_report(runtime: Path) -> dict:
    python, browser = _known_names()
    return {
        "note": OVERLAP,
        "suites": [
            _suite(runtime / filename, label, python if label == "pytest" else browser)
            for label, filename in SUITES.items()
        ],
    }


def tests_markdown(report: dict) -> str:
    lines = [
        "# 测试结果",
        "",
        OVERLAP,
        "",
        "| 套件 | 用例 | 通过 | 失败 | 错误 | 跳过 | 耗时（秒） |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for s in report["suites"]:
        lines.append(
            f"| {s['name']} | {s['tests']} | {s['passed']} | {s['failures']} | "
            f"{s['errors']} | {s['skipped']} | {s['seconds']} |"
        )
    for s in report["suites"]:
        lines.extend(
            ["", f"## {s['name']}", "", "| 用例 | 结果 | 耗时（秒） |", "| --- | --- | ---: |"]
        )
        lines.extend(f"| {c['name']} | {c['result']} | {c['seconds']} |" for c in s["cases"])
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", choices=("cost", "tests", "all"))
    parser.add_argument("--runtime", type=Path, default=ROOT / "runtime")
    parser.add_argument("--reports", type=Path, default=ROOT / "reports")
    args = parser.parse_args(argv)
    generators = {"cost": (cost_report, cost_markdown), "tests": (junit_report, tests_markdown)}
    failed = False
    for name, (collect, render) in generators.items():
        if args.report not in ("all", name):
            continue
        try:
            report = collect(args.runtime)
            md = render(report)
            data = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        except (OSError, sqlite3.Error, ET.ParseError, ValueError, KeyError):
            print(f"{name}: missing, inconsistent or invalid input; no update", file=sys.stderr)
            failed = True
            continue
        args.reports.mkdir(parents=True, exist_ok=True)
        (args.reports / f"{name}.json").write_text(data, encoding="utf-8")
        (args.reports / f"{name}.md").write_text(md, encoding="utf-8")
        print(f"{name}.json + {name}.md")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
