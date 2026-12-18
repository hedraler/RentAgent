"""Generate the read-only comparison of recorded parser outputs, without model access."""

import json
from pathlib import Path

from backend.parse import Filters
from evals.common import ROOT

from . import field_errors, parse_summary

ARMS = ("local", "qwen", "combined")
FIELDS = {
    "district": "区县",
    "mode": "租赁方式",
    "minimum": "月租下限",
    "minimumExclusive": "不含下限",
    "budget": "月租上限",
    "budgetExclusive": "不含上限",
    "rooms": "卧室数",
    "halls": "客厅数",
    "minArea": "面积下限",
    "maxArea": "面积上限",
    "balcony": "需要阳台",
    "facing": "房屋朝向",
    "cat": "必须可养猫",
    "preferCat": "偏好可养猫",
    "bathroom": "必须有独卫",
    "preferBath": "偏好独卫",
    "quiet": "偏好安静",
    "quietRequired": "必须安静",
    "station": "通勤终点",
    "minutes": "通勤时长上限",
    "commuteMode": "通勤方式",
    "condition": "通勤时点",
    "order": "排序方式",
}


def comparison(report: dict, labels: list[dict]) -> dict:
    """Verify each final state. Only include the fields the browser actually needs."""
    if report["evaluatedFields"] != list(Filters.model_fields) or set(FIELDS) != set(
        Filters.model_fields
    ):
        raise ValueError("Incompatible field definitions")
    parse_summary(report, labels)
    rows = []
    for row in report["records"]:
        previous, expected = row["previous"], row["expected"]
        outputs, passed = {}, {}
        for arm in ARMS:
            run = row["runs"][arm]
            patch = run.get("patch")
            outputs[arm] = patch
            errors = (
                list(field_errors(previous, expected, patch))
                if patch is not None
                else ["invalid_response"]
            )
            if errors != run["errors"] or run["ok"] != (not errors):
                raise ValueError("Inconsistent parser comparison")
            passed[arm] = not errors
        rows.append(
            {
                "id": row["id"],
                "text": row["text"],
                "previous": previous,
                "expected": expected,
                "patches": outputs,
                "passed": passed,
                "path": row["parser"],
                "ms": row["ms"],
                "calls": row["usage"]["calls"],
                "cost": row["usage"]["costCny"],
            }
        )
    if not rows or len(rows) != len({r["id"] for r in rows}):
        raise ValueError("Empty or repeated parser samples")
    for arm in ARMS:
        failed = [r["id"] for r in rows if not r["passed"][arm]]
        score = report["summary"][arm]
        if (
            score["failures"] != failed
            or score["count"] != len(rows)
            or score["success"] != len(rows) - len(failed)
        ):
            raise ValueError("Incorrect parser summary")
    return {"fields": FIELDS, "defaults": Filters().model_dump(), "rows": rows}


def render() -> str:
    report = json.loads((ROOT / "reports/verified/parsing-prospective.json").read_text("utf8"))
    labels = json.loads((ROOT / "evals/prospective.json").read_text("utf8"))
    payload = json.dumps(
        comparison(report, labels), ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    payload = payload.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    template = Path(__file__).with_name("view.html").read_text("utf8")
    if template.count("__PARSING_DATA__") != 1:
        raise ValueError("Missing comparison data slot")
    return template.replace("__PARSING_DATA__", payload)


if __name__ == "__main__":
    page = ROOT / "docs/parsing.html"
    page.write_text(render(), encoding="utf8", newline="\n")
    print(f"Parser comparison: {page.stat().st_size} bytes")
