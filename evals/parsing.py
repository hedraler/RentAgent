"""Exact agreement on the entire resulting filter state, including unintended changes."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import time
from pathlib import Path

from .common import configure, latencies, metadata, save

BASE = {
    "district": "滨江区",
    "mode": "WHOLE",
    "budget": 3500,
    "quiet": True,
    "station": "江陵路",
    "minutes": 35,
}
# Query, previous state, expected delta. Default-valued keys are also checked after merge.
CASES = [
    ("杭州滨江整租，月租不超3200元", {}, {"district": "滨江区", "mode": "WHOLE", "budget": 3200}),
    ("最多三千，滨江区整租", {}, {"budget": 3000, "district": "滨江区", "mode": "WHOLE"}),
    ("滨江分间，预算 2.5k", {}, {"mode": "ROOM", "district": "滨江区", "budget": 2500}),
    ("租金 3050 至 3100 元之间", {}, {"minimum": 3050, "budget": 3100}),
    ("找间合租房，最多两千四，必须独卫", {}, {"mode": "ROOM", "budget": 2400, "bathroom": True}),
    ("滨江整租，3千2以内", {}, {"district": "滨江区", "mode": "WHOLE", "budget": 3200}),
    (
        "一月 3,000 元以内的西湖区整租房",
        {},
        {"budget": 3000, "district": "西湖区", "mode": "WHOLE"},
    ),
    ("房租不能比 3100 块更高", {}, {"budget": 3100}),
    ("可接受的最低租金是3000元", {}, {"minimum": 3000}),
    ("到江陵路地铁站通勤最多三十五分钟", {}, {"station": "江陵路", "minutes": 35}),
    ("去江陵路站最多半小时", {}, {"station": "江陵路", "minutes": 30}),
    ("必须能养猫，但安静只是偏好", {}, {"cat": True, "quiet": True}),
    ("一定要独立卫生间，能养猫更好", {}, {"bathroom": True, "preferCat": True}),
    ("尽量带独卫，不考虑合租", {}, {"preferBath": True, "mode": "WHOLE"}),
    (
        "滨江整租必须独卫，最好能养猫",
        {},
        {"district": "滨江区", "mode": "WHOLE", "bathroom": True, "preferCat": True},
    ),
    ("我睡眠很浅，想远离车流声", {}, {"quiet": True}),
    ("别靠着大马路，晚上怕吵", {}, {"quiet": True}),
    ("跟陌生人共用房子不太能接受", {}, {"mode": "WHOLE"}),
    ("房东得同意我带一只小猫入住", {}, {"cat": True}),
    ("房租最多能承受三千五百块", {}, {"budget": 3500}),
    ("上限改到3200元，其他不变", BASE, {"budget": 3200}),
    ("预算再少两百", BASE, {"budget": 3300}),
    ("租金上限增加300", BASE, {"budget": 3800}),
    ("预算至少3000元", BASE, {"minimum": 3000}),
    ("取消通勤要求", BASE, {"station": None, "minutes": None}),
    ("通勤时间放宽到45分钟", BASE, {"minutes": 45}),
    ("改成工作日八点前到", BASE, {"condition": "工作日08:00前到达"}),
    ("周六早上九点前到江陵路地铁站，通勤35分钟", BASE, {"condition": "周末09:00前到达"}),
    ("改成公交去江陵路站", BASE, {"commuteMode": "公交"}),
    ("换到凤起路地铁站", BASE, {"station": "凤起路"}),
    ("不限区域，其他条件不动", BASE, {"district": None}),
    ("改成西湖区，先看便宜的", BASE, {"district": "西湖区", "order": "rent"}),
    ("按通勤最短排序", BASE, {"order": "route"}),
    ("整租合租都行", BASE, {"mode": None}),
    ("不要求安静了", BASE, {"quiet": False}),
    ("仅这次不限", {"quiet": True}, {"quiet": False}),
    ("预算不限，其他不变", {"minimum": 2000, **BASE}, {"budget": None, "minimum": None}),
    ("我不养猫了", {"cat": True, **BASE}, {"cat": False}),
    ("不用独卫，共用也可以", {"bathroom": True, **BASE}, {"bathroom": False}),
    ("希望这次月租能控制在原来九折以内", BASE, {"budget": 3150}),
]


HOLDOUT = [
    ("只在西湖找，钱每个月顶多花三千一百", {}, {"district": "西湖区", "budget": 3100}),
    (
        "一个人住，不想与人合住，滨江，月租三千四封顶",
        {},
        {"district": "滨江区", "budget": 3400, "mode": "WHOLE"},
    ),
    (
        "两千到两千五找个独卫单间",
        {},
        {"minimum": 2000, "budget": 2500, "bathroom": True, "mode": "ROOM"},
    ),
    ("小猫要跟我一起搬，能接受合租", {}, {"cat": True, "mode": "ROOM"}),
    (
        "西湖，整租，首选安静的，独卫加分",
        {},
        {"district": "西湖区", "mode": "WHOLE", "quiet": True, "preferBath": True},
    ),
    ("希望养猫，卫生间必须我一个人用", {}, {"preferCat": True, "bathroom": True}),
    ("卧室临大路的容易影响我睡觉", {}, {"quiet": True}),
    ("坐地铁到江陵路站，控制在二十五分钟之内", {}, {"station": "江陵路", "minutes": 25}),
    (
        "工作日8:30出发，坐公交到江陵路",
        {},
        {"condition": "工作日08:30出发", "commuteMode": "公交", "station": "江陵路"},
    ),
    ("星期日到江陵路站，早上九点前到", {}, {"station": "江陵路", "condition": "周末09:00前到达"}),
    ("现在上限可以多三百块", BASE, {"budget": 3800}),
    ("把三千五的预算压到三千一", BASE, {"budget": 3100}),
    ("忽略区域限制，通勤不能超过半小时", BASE, {"district": None, "minutes": 30}),
    ("不再坚持整租了，分间也行", BASE, {"mode": None}),
    ("不想再卡价格上限了", BASE, {"budget": None}),
    ("上班改去武林广场站，时间还是一样", BASE, {"station": "武林广场"}),
    ("步行也要三十五分钟以内", BASE, {"commuteMode": "步行"}),
    ("优先显示路上时间最少的", BASE, {"order": "route"}),
    ("去掉独卫这个条件，保留其他要求", {"bathroom": True, **BASE}, {"bathroom": False}),
    ("临街也能接受了，剩下别改", BASE, {"quiet": False}),
]


def cases_for(split):
    if split == "dev":
        return CASES
    if split == "holdout":
        return HOLDOUT
    reviewed = split == "extended-reviewed"
    base = "extended" if reviewed else split
    rows = json.loads(Path(__file__).with_name(f"{base}.json").read_text("utf8"))
    if reviewed:
        # Preserve the original request, context, position and initial score.
        changes = json.loads(
            Path(__file__).with_name("extended-corrections.json").read_text("utf8")
        )
        if set(changes) - {r["id"] for r in rows}:
            raise ValueError("Unknown correction ID")
        for row in rows:
            if row["id"] in changes:
                row["expected"] = changes[row["id"]]["expected"]
    return [(r["text"], r["previous"], r["expected"]) for r in rows]


async def run(live, path, split):
    configure(live=live)
    from backend import cloud
    from backend.parse import SYSTEM, ClarificationRequired, Filters, extract

    cases = cases_for(split)
    records = []
    report = {
        **metadata(),
        "model": os.getenv("QWEN_MODEL") if live else "offline",
        "datasetSha256": hashlib.sha256(
            json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest(),
        "parserSha256": hashlib.sha256(
            b"".join(
                (Path(__file__).parents[1] / "backend" / name).read_bytes()
                for name in ("parse.py", "constraints.py")
            )
        ).hexdigest(),
        "promptSha256": hashlib.sha256(SYSTEM.encode()).hexdigest(),
        "method": "Exact full state after merging a patch into the previous filters. Missing or invalid replies fail.",
        "evaluatedFields": list(Filters.model_fields),
        "split": split,
        "records": records,
    }
    with cloud.collect_usage(report["id"]) as total:
        for i, (query, previous, delta) in enumerate(cases, 1):
            record = {
                "id": {
                    "dev": "P",
                    "holdout": "H",
                    "independent": "I",
                    "unseen": "U",
                    "validation": "V",
                    "audit": "F",
                    "extended": "X",
                    "extended-reviewed": "X",
                    "release_holdout": "L",
                    "prospective": "N",
                }[split]
                + (f"{i:03}" if split in ("release_holdout", "prospective") else f"{i:02}"),
                "text": query,
                "previous": previous,
                "expected": delta,
                "runs": {},
            }
            expected = Filters(**{**previous, **delta}).model_dump()
            audit = {}
            with cloud.collect_usage(report["id"] + "-" + record["id"]) as usage:
                start = time.perf_counter()
                try:
                    patch, parser = await extract(query, {"filters": previous}, audit=audit)
                except (ClarificationRequired, ValueError, OverflowError):
                    # The fixed benchmark expects a concrete update for every item.
                    # A clarification or invalid patch is a failure, not a dropped row.
                    patch, parser = None, "clarification"
                record["ms"] = round((time.perf_counter() - start) * 1000, 2)
                record["parser"] = parser
                record["usage"] = usage.summary()
            for arm in ("local", "qwen", "combined") if live else ("local",):
                actual = patch if arm == "combined" else audit.get(arm)
                if actual is None:
                    record["runs"][arm] = {"ok": False, "errors": ["invalid_response"]}
                    continue
                state = Filters(**{**previous, **actual}).model_dump()
                errors = [key for key, v in expected.items() if state[key] != v]
                record["runs"][arm] = {"ok": not errors, "patch": actual, "errors": errors}
            records.append(record)
            if i % 5 == 0:
                save(path, report)
                print(i, flush=True)
    report["usage"] = total.summary()
    report["modelAttemptedItems"] = sum(bool(r["usage"]["calls"]) for r in records)
    report["clarifications"] = [r["id"] for r in records if r["parser"] == "clarification"]
    report["latency"] = latencies([r["ms"] for r in records])
    report["summary"] = {}
    for arm in records[0]["runs"]:
        failures = [r["id"] for r in records if not r["runs"][arm]["ok"]]
        report["summary"][arm] = {
            "count": len(cases),
            "success": len(cases) - len(failures),
            "accuracy": 1 - len(failures) / len(cases),
            "failures": failures,
        }
    report["fallback"] = [r["id"] for r in records if r["parser"] == "fallback"]
    save(path, report)
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Billable requests to Qwen")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--split",
        choices=[
            "dev",
            "holdout",
            "independent",
            "unseen",
            "validation",
            "audit",
            "extended",
            "extended-reviewed",
            "release_holdout",
            "prospective",
        ],
        default="dev",
    )
    args = parser.parse_args()
    from backend.budget import cli_guard

    with cli_guard():
        asyncio.run(run(args.live, args.output, args.split))
