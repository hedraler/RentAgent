"""Single-writer local journal for the separately authorized public-document job."""

from __future__ import annotations

import asyncio
import math
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .. import budget, cloud
from .documents import INDEX_VERSION, sha
from .index import DIM, MODEL, VECTOR


def check_authorization(env):
    if (
        env not in {"dev", "test"}
        or env != os.getenv("RENT_ENV")
        or os.getenv("RENT_SOURCE") != "enjoyrent"
        or os.getenv("RENT_VECTORS") != "cloud"
        or os.getenv("RENT_PHASE") not in {"5", "6"}
        or os.getenv("RENT_BUDGET_ID") != budget.BUDGET_ID
        or budget.ledger_path() != budget.LIVE.resolve()
        or cloud.grant_status() != "reviewed-inputs-only"
    ):
        raise budget.CloudError("document_grant_required")
    budget.check()


class DocumentJournal:
    """Store only content digests and float32 results. Missing responses stay pending for review."""

    def __init__(self, directory, env):
        if env not in {"dev", "test", "exercise", "bench", "prod"}:
            raise ValueError("Unknown environment")
        self.env = env
        self.path = Path(directory).resolve(strict=True) / ("pg-public-" + env + ".sqlite3")
        if self.path.is_symlink():
            raise ValueError("Expected local journal")
        with self.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS embeddings(
                content_key TEXT PRIMARY KEY, run_id TEXT NOT NULL, result BLOB,
                started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def key(self, doc):
        return sha(f"{self.env}:{MODEL}:{DIM}:{INDEX_VERSION}:{doc.uid}:{sha(doc.text)}")

    def reserve(self, docs, run_id, approved):
        found, pending = {}, []
        with self.connection() as db:
            for doc in docs:
                key = self.key(doc)
                row = db.execute(
                    "SELECT result FROM embeddings WHERE content_key=?", (key,)
                ).fetchone()
                if row:
                    if row[0] is None:
                        if approved:
                            raise budget.CloudError("uncertain_document_receipt")
                        continue
                    values = list(VECTOR.unpack(row[0]))
                    self.validate(values)
                    found[key] = values
                elif approved:
                    db.execute(
                        "INSERT INTO embeddings(content_key,run_id) VALUES(?,?)", (key, run_id)
                    )
                    pending.append(doc)
        return found, pending

    @staticmethod
    def validate(vector):
        if (
            len(vector) != DIM
            or not all(math.isfinite(v) and abs(v) <= 65504 for v in vector)
            or sum(x * x for x in vector) < 1e-20
        ):
            raise ValueError("Unusable document vector")

    def record(self, run_id, pending, vectors):
        with self.connection() as db:
            for doc, vector in zip(pending, vectors, strict=True):
                self.validate(vector)
                if (
                    db.execute(
                        """UPDATE embeddings SET result=?
                    WHERE content_key=? AND run_id=? AND result IS NULL""",
                        (VECTOR.pack(*vector), self.key(doc), run_id),
                    ).rowcount
                    != 1
                ):
                    raise RuntimeError("Unexpected document receipt")

    def unreserved(self, run_id):
        with self.connection() as db:
            db.execute("DELETE FROM embeddings WHERE run_id=? AND result IS NULL", (run_id,))

    async def obtain(self, docs, *, approved):
        if approved:
            check_authorization(self.env)
        # One ledger correlation ID per batch, including a durable intention before dispatch.
        from uuid import uuid4

        with cloud.collect_usage(uuid4().hex) as usage:
            found, pending = await asyncio.to_thread(self.reserve, docs, usage.run_id, approved)
            if pending:
                try:
                    # The existing client also enforces the exact reviewed input hashes,
                    # the shared durable grant and budget before dispatching a request.
                    vectors = await cloud.embed([d.text for d in pending], kind="document")
                except budget.CloudError:
                    if not usage.records:
                        # No reservation was ever granted. An uncertain send must not be replayed.
                        await asyncio.to_thread(self.unreserved, usage.run_id)
                    raise
                await asyncio.to_thread(self.record, usage.run_id, pending, vectors)
                found.update((self.key(d), v) for d, v in zip(pending, vectors, strict=True))
            return [found.get(self.key(doc)) for doc in docs]
