"""Public projection job. Cache-only unless explicitly given reviewed-input authorization."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import sqlite3
import ssl
import time
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from .. import budget, cloud
from .documents import INDEX_VERSION, sha
from .index import DIM, MODEL, VECTOR
from .pg_documents import DocumentJournal, check_authorization
from .projection import Projection


class PublicCache:
    """Use the same content key as Projection without Milvus credentials or SQLite writes."""

    def __init__(self, directory, env):
        self.db = "erms_" + env
        self.tag = sha(f"{self.db}:{env}:{MODEL}:{DIM}:{INDEX_VERSION}")
        self.path = (Path(directory) / "public-vectors.sqlite3").resolve(strict=True)

    def lookup(self, documents):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            if db.execute("SELECT environment FROM metadata").fetchall() != [(self.db,)]:
                raise ValueError("Wrong cache environment")
            vectors = []
            for doc in documents:
                key = sha(f"{self.tag}:{doc.uid}:{sha(doc.text)}")
                row = db.execute("SELECT data FROM vectors WHERE cache_key=?", (key,)).fetchone()
                if not row or not isinstance(row[0], bytes) or len(row[0]) != VECTOR.size:
                    vectors.append(None)
                    continue
                vector = VECTOR.unpack(row[0])
                valid = any(vector) and all(math.isfinite(v) and abs(v) <= 65504 for v in vector)
                vectors.append(list(vector) if valid else None)
            return vectors


class Worker:
    def __init__(self, env, key, client, cache=None, *, journal=None, approved_documents=False):
        endpoint = urlsplit(str(client.base_url))
        if (
            env not in {"dev", "test", "exercise", "bench", "prod"}
            or not endpoint.hostname
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.query
            or endpoint.fragment
            or endpoint.path not in ("", "/")
            or endpoint.scheme not in {"https", "http"}
            or (endpoint.scheme == "http" and (env == "prod" or endpoint.hostname != "127.0.0.1"))
            or not isinstance(key, RSAPrivateKey)
            or key.key_size < 2048
        ):
            raise ValueError("Invalid private search endpoint or worker identity")
        if approved_documents and journal is None or journal is not None and journal.env != env:
            raise ValueError("Missing or mismatched worker journal")
        self.journal = journal
        self.approved_documents = approved_documents
        self.env, self.key, self.client, self.cache = env, key, client, cache

    async def _post(self, operation, body):
        if operation not in ("claim", "commit"):
            raise ValueError("Unsupported operation")
        path = "/internal/semantic/" + operation
        now = int(time.time())
        payload = {
            "iss": f"erms/{self.env}/vector-worker",
            "aud": f"erms/{self.env}/search",
            "sub": "0",
            "token_use": "vector-task",
            "scope": "POST " + path,
            "iat": now,
            "exp": now + 20,
            "jti": str(uuid4()),
            "requestId": str(uuid4()),
        }
        token = jwt.encode(payload, self.key, algorithm="RS256", headers={"kid": "vector-worker"})
        reply = await self.client.post(
            path, json=body, headers={"X-Er-Delegation": token}, follow_redirects=False
        )
        reply.raise_for_status()
        result = reply.json()
        if not isinstance(result, list) or not all(isinstance(t, dict) for t in result):
            raise ValueError("Invalid search worker response")
        return result

    async def batch(self, generation, limit=8):
        if type(generation) is not int or not 0 < generation < 2**63 or not 1 <= limit <= 8:
            raise ValueError("Invalid generation or batch size")
        tasks = await self._post("claim", {"generation": generation, "limit": limit})
        if not tasks:
            return []
        if len(tasks) > limit or len({t["unitId"] for t in tasks}) != len(tasks):
            raise ValueError("Unexpected task count")
        docs = []
        for task in tasks:
            if (
                task["generation"] != generation
                or task["model"] != MODEL
                or task["dimensions"] != DIM
                or task["template"] != INDEX_VERSION
                or not re.fullmatch("[a-f0-9]{64}", task["sourceDigest"])
                or str(UUID(task["leaseId"])) != task["leaseId"]
                or not task["unit"]
            ):
                raise ValueError("Unexpected task identity")
            docs.append(Projection.decode(task))
        vectors = (
            await asyncio.to_thread(self.cache.lookup, docs) if self.cache else [None] * len(docs)
        )
        results = []
        for task, doc, vector in zip(tasks, docs, vectors, strict=True):
            result = {
                k: task[k]
                for k in (
                    "generation",
                    "unitId",
                    "revision",
                    "sourceDigest",
                    "leaseId",
                    "model",
                    "template",
                )
            }
            results.append(
                dict(
                    result,
                    text=doc.text,
                    docKey=doc.key,
                    vector=vector,
                    original=json.dumps(
                        doc.original, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                    ),
                )
            )
        # Check the current revision and try server-side vector reuse before any model call.
        states = await self.commit(results)
        missing = [i for i, state in enumerate(states) if state == "MISSING"]
        if self.journal and missing:
            values = await self.journal.obtain(
                [docs[i] for i in missing], approved=self.approved_documents
            )
            ready = [
                (i, dict(results[i], vector=v))
                for i, v in zip(missing, values, strict=True)
                if v is not None
            ]
            if ready:
                new_states = await self.commit([row for _, row in ready])
                for (i, _), state in zip(ready, new_states, strict=True):
                    states[i] = state
        return states

    async def commit(self, results):
        receipts = await self._post("commit", results)
        if [r["unitId"] for r in receipts] != [t["unitId"] for t in results] or any(
            r["state"] not in ("DONE", "MISSING", "STALE") for r in receipts
        ):
            raise ValueError("Incomplete task receipts")
        return [r["state"] for r in receipts]


async def run(generation, batches, approved_documents=False):
    if os.getenv("RENT_SOURCE") != "enjoyrent" or not 1 <= batches <= 10000:
        raise ValueError("Invalid platform worker configuration")
    env = os.environ["RENT_ENV"]
    if approved_documents:
        check_authorization(env)
    state = os.getenv("RENT_VECTOR_STATE")
    if approved_documents and not state:
        raise ValueError("Durable vector receipts required")
    journal = await asyncio.to_thread(DocumentJournal, state, env) if state else None
    raw = await asyncio.to_thread(Path(os.environ["RENT_VECTOR_WORKER_KEY"]).read_bytes)
    key = load_pem_private_key(raw, password=None)
    directory = os.getenv("RENT_INDEX_DIR")
    cache = await asyncio.to_thread(PublicCache, directory, env) if directory else None
    ctx = ssl.create_default_context(cafile=os.getenv("RENT_VECTOR_CA"))
    async with httpx.AsyncClient(
        base_url=os.environ["RENT_SEARCH_WRITER_URL"],
        trust_env=False,
        verify=ctx,
        timeout=httpx.Timeout(8, connect=2),
        limits=httpx.Limits(max_connections=2),
    ) as client:
        worker = Worker(
            env, key, client, cache, journal=journal, approved_documents=approved_documents
        )
        counts = Counter()
        with cloud.collect_usage() as usage:
            for _ in range(batches):
                states = await worker.batch(generation)
                counts.update(states)
                if len(states) < 8:
                    break
        return {
            "generation": generation,
            "modelCalls": len(usage.records),
            "receipts": dict(counts),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation", required=True, type=int)
    parser.add_argument("--batches", default=1, type=int)
    parser.add_argument(
        "--approved-documents",
        action="store_true",
        help="Use existing reviewed public input authorization only for missing documents",
    )
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args.generation, args.batches, args.approved_documents))))
    except budget.BudgetExceeded as exc:
        print(json.dumps(exc.notice, ensure_ascii=False))
        raise SystemExit(budget.STOP_STATUS) from None
    except (
        KeyError,
        TypeError,
        ValueError,
        OSError,
        RuntimeError,
        sqlite3.Error,
        httpx.HTTPError,
    ) as exc:
        raise SystemExit("Vector job stopped: " + type(exc).__name__) from None
