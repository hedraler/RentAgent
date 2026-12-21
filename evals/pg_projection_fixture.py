"""Two fixed synthetic units for the disposable PG/Cloud exercise. No model credentials."""

import asyncio
import json
import os
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from backend.retrieval.index import DIM
from backend.retrieval.pg_job import Worker


class FixtureCache:
    @staticmethod
    def lookup(documents):
        if {doc.uid for doc in documents} != {"81", "82"} or any(
            doc.revision != 1 or str(doc.original.get("propertyId")) != str(1000 + int(doc.uid))
            for doc in documents
        ):
            raise ValueError("Unexpected exercise data")
        vectors = []
        for doc in documents:
            values = [0.0] * DIM
            values[int(doc.uid) % 2] = 1.0
            vectors.append(values)
        return vectors


async def exercise():
    if os.environ.get("RENT_ENV") != "exercise" or os.environ.get("RENT_VECTORS") != "offline":
        raise RuntimeError("Only available in an isolated, offline exercise")
    generation = int(os.environ.get("ER_EXERCISE_GENERATION", "1"))
    if generation not in (1, 2):
        raise ValueError("Unexpected exercise generation")
    path = Path(os.environ["RENT_VECTOR_WORKER_KEY"])
    data = await asyncio.to_thread(path.read_bytes)
    key = load_pem_private_key(data, password=None)
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:24607", trust_env=False, timeout=6
    ) as client:
        worker = Worker("exercise", key, client, FixtureCache())
        states = await worker.batch(generation)
        if states != ["DONE", "DONE"] or await worker.batch(generation):
            raise RuntimeError("Unexpected worker receipts")
        print(json.dumps({"generation": generation, "committed": len(states), "modelCalls": 0}))


if __name__ == "__main__":
    asyncio.run(exercise())
