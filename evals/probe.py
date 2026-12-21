"""Explicit, short metered connectivity checks. Only synthetic data leaves this host."""

import argparse
import asyncio
import json

from dotenv import load_dotenv

from backend import cloud
from backend.budget import BudgetExceeded


async def probe(name):
    with cloud.collect_usage() as usage:
        try:
            if name == "chat":
                msg = await cloud.chat(
                    [
                        {
                            "role": "system",
                            "content": "抽取月租上限整数元，输出 JSON，仅包含 budget 字段。",
                        },
                        {"role": "user", "content": "杭州整租三千二以内"},
                    ],
                    max_tokens=48,
                )
                valid = json.loads(msg["content"]) == {"budget": 3200}
            elif name == "embedding":
                vectors = await cloud.embed(["杭州滨江整租", "安静的内院卧室"])
                valid = len(vectors) == 2 and vectors[0] != vectors[1]
            elif name == "rerank":
                pairs = await cloud.rerank(
                    "希望卧室不临街", ["沿街，有车流声", "卧室朝内院，远离主路"]
                )
                valid = pairs[0][0] == 1
            else:
                raise ValueError("unknown check")
            result = "passed" if valid else "unexpected"
        except BudgetExceeded:
            raise
        except cloud.CloudError as exc:
            result = str(exc)
        except (KeyError, TypeError, ValueError):
            result = "invalid_response"
    return {"probe": name, "result": result, **usage.summary()}


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("probes", nargs="+", choices=("chat", "embedding", "rerank"))
    args = parser.parse_args()
    load_dotenv(cloud.ROOT / ".env", override=False)
    failed = False
    for name in args.probes:
        result = await probe(name)
        print(json.dumps(result), flush=True)
        if result["result"] != "passed":
            failed = True
            if result["result"] in {"http_401", "http_403", "connect_error", "budget_exhausted"}:
                break
    print(json.dumps(cloud.ledger_summary()))
    return int(failed)


if __name__ == "__main__":
    from backend.budget import cli_guard

    with cli_guard():
        raise SystemExit(asyncio.run(main()))
